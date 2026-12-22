"""proposals/<id>.json and proposals/decisions.jsonl: what learn proposes and what people decided.

A proposal file holds one rule, the evidence behind it, the replay result and the prover
verdicts. It has no timestamp and is written with sorted keys, so a rerun is byte-identical.
decisions.jsonl is append-only: one line per approval or rejection, the first decision for an id
stands. Both live under the workspace root and are untrusted on read: size capped, symlinks and
FIFOs refused, every field type-checked, and any fault raises ProposalsError naming the file
(file:line for decisions.jsonl).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TypeGuard, TypeVar, assert_never, get_args

from agent_greenflag.engine.builtin import clean_text, display_value, is_unsafe_char
from agent_greenflag.learn.mine import CandidateKind
from agent_greenflag.rules import Effect, Rule, parse_rules
from agent_greenflag.workspace import (
    SESSION_ID_PATTERN,
    SymlinkError,
    UnreadableFileError,
    append_line,
    exclusive_lock,
    open_regular_file,
    parse_json_object,
    refuse_symlink,
)

SCHEMA_VERSION = 1
FOLDER_NAME = "proposals"
DECISIONS_FILE = "decisions.jsonl"
DECISIONS_LOCK = ".decisions.lock"
MAX_FILE_BYTES = 1_000_000
MAX_WHO_CHARS = 100
MAX_NOTE_CHARS = 500
MAX_NAME_CHARS = 64
# A rule id the rules parser reads as one word, kept to plain ASCII and a length cap.
RULE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.\-]*")
MAX_TEXT_CHARS = 1_000
MAX_LIST = 5
MAX_PROPERTIES = 100
_ECHO_CHARS = 40

PatternKind = CandidateKind
Verdict = Literal["proved", "fail", "timeout"]
DecisionKind = Literal["approved", "rejected"]
PATTERN_KINDS: tuple[str, ...] = get_args(PatternKind)
VERDICTS: tuple[str, ...] = get_args(Verdict)
DECISION_KINDS: tuple[str, ...] = get_args(DecisionKind)

_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")  # tests pin it equal to the miner's name pattern
MAX_INT = 2**31
_ID_KIND = re.compile(r"learned-(precedes|count)-[0-9a-f]{8}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_WHEN = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z")

_PROPOSAL_KEYS = {
    "schema_version", "id", "rule", "source", "sentence", "rules_sha256",
    "pattern", "evidence", "replay", "prover",
}  # fmt: skip
_DECISION_KEYS = {
    "schema_version", "id", "proposal_sha256", "rule", "decision",
    "who", "when", "note", "verification", "name",
}  # fmt: skip

T = TypeVar("T")


class ProposalsError(ValueError):
    """A proposals file cannot be read or written. The message names the file, plus the line."""


@dataclass(frozen=True, slots=True)
class Pattern:
    """What was mined. `tool` is guarded; `before` is the tool that must come first (precedes)."""

    kind: PatternKind
    tool: str
    before: str | None = None
    join: str | None = None
    bound: int | None = None


@dataclass(frozen=True, slots=True)
class Evidence:
    sessions_with_target: int
    supporting: int
    contradicting: int
    examples: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Blocked:
    """One call the rule would have blocked in replay. `location` is file:line."""

    session: str
    seq: int
    location: str


@dataclass(frozen=True, slots=True)
class Replay:
    """Replay result. `blocked` holds at most MAX_LIST examples: the writer must truncate."""

    sessions: int
    newly_blocked: int
    clean_affected: int
    blocked: tuple[Blocked, ...] = ()


@dataclass(frozen=True, slots=True)
class Prover:
    depth: int
    example_block: bool
    target_reachable: bool
    properties: tuple[tuple[str, Verdict], ...] = ()


@dataclass(frozen=True, slots=True)
class Proposal:
    id: str
    rule: str
    pattern: Pattern
    evidence: Evidence
    replay: Replay
    prover: Prover
    rules_sha256: str  # workspace.rules_digest of the rules learn ran against
    source: str = "miner"
    sentence: str | None = None  # one plain-English line; part of the stored bytes and digest


@dataclass(frozen=True, slots=True)
class Decision:
    id: str
    proposal_sha256: str
    rule: str
    decision: DecisionKind
    who: str
    when: str
    note: str | None = None
    verification: tuple[tuple[str, Verdict], ...] | None = None
    name: str | None = None  # the rule id chosen at approval; None keeps the proposal id


# ---------------------------------------------------------------- public API


def with_article(word: str) -> str:
    """`a word` or `an word`: `an` when the first letter is a vowel letter (a, e, i, o, u).

    A letter heuristic, not phonetics: names are identifiers, so "a hour" style gaps are accepted.
    """
    return f"{'an' if word[:1].lower() in 'aeiou' else 'a'} {word}"


def precedence_note(pattern: Pattern) -> str:
    """Explain the learned rule without changing stored sentences or proposal digests."""
    if pattern.kind == "precedes":
        return "This checks earlier authorization only. Completion and success are not required."
    return ""


def plain_sentence(pattern: Pattern) -> str:
    """One plain-English sentence for a pattern, built only from its validated names and numbers.

    Raises ValueError when the pattern lacks the field its kind needs (`before`, `bound`).
    """
    tool = with_article(display_value(pattern.tool))
    opener = tool[0].upper() + tool[1:]
    same = f" the same {display_value(pattern.join)}" if pattern.join else ""
    match pattern.kind:
        case "precedes":
            if pattern.before is None:
                raise ValueError("a precedes pattern needs a tool that comes first")
            needed = with_article(display_value(pattern.before))
            on = f" on{same}" if same else ""
            return f"{opener} needs {needed}{on} earlier in this session."
        case "count":
            if pattern.bound is None:
                raise ValueError("a count pattern needs a bound")
            name = display_value(pattern.tool)
            repeats = name if pattern.bound == 1 else f"{name}s"
            of = f" of{same}" if same else ""
            return (
                f"{opener} is stopped after {display_value(pattern.bound)} "
                f"earlier {repeats}{of} in this session."
            )
        case _ as unreachable:
            assert_never(unreachable)


def proposal_digest(proposal: Proposal) -> str:
    """SHA-256 of the exact bytes write_proposal stores, to pin a decision to a version."""
    return hashlib.sha256(_proposal_bytes(proposal)).hexdigest()


def utc_now() -> str:
    """The current UTC time as ISO 8601 with a Z suffix, to the second."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_decision(
    proposal: Proposal,
    decision: DecisionKind,
    who: str,
    note: str | None = None,
    verification: tuple[tuple[str, Verdict], ...] | None = None,
    clock: Callable[[], str] = utc_now,
    name: str | None = None,
) -> Decision:
    """Build a decision on proposal, stamped by clock. Validated when appended."""
    return Decision(
        id=proposal.id,
        proposal_sha256=proposal_digest(proposal),
        rule=proposal.rule,
        decision=decision,
        who=who,
        when=clock(),
        note=note,
        verification=verification,
        name=name,
    )


def write_proposal(root: Path, proposal: Proposal) -> Path:
    """Write proposals/<id>.json atomically (temp file in the same folder, then os.replace)."""
    _validate_proposal(proposal)
    folder = root / FOLDER_NAME
    target = folder / f"{proposal.id}.json"
    try:
        refuse_symlink(folder)
        folder.mkdir(parents=True, exist_ok=True)
        refuse_symlink(target)
    except (SymlinkError, OSError) as err:
        raise ProposalsError(_say(err)) from err
    data = _proposal_bytes(proposal)
    temp: Path | None = None
    try:
        fd, temp_name = tempfile.mkstemp(dir=folder, prefix=".proposal-", suffix=".tmp")
        temp = Path(temp_name)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temp, target)
    except OSError as err:
        if temp is not None:
            temp.unlink(missing_ok=True)
        raise ProposalsError(
            f"{_shown(target)}: cannot write: {err.strerror or 'os error'}"
        ) from err
    return target


def read_proposals(root: Path) -> list[Proposal]:
    """Read every proposals/*.json, sorted by id. A missing folder reads as empty."""
    folder = root / FOLDER_NAME
    try:
        refuse_symlink(folder)
        if not folder.exists():
            return []
        paths = sorted(folder.glob("*.json"))
    except (SymlinkError, OSError) as err:
        raise ProposalsError(_say(err)) from err
    return sorted((_read_proposal(path) for path in paths), key=lambda found: found.id)


def read_decisions(root: Path) -> list[Decision]:
    """Read decisions.jsonl in file order. A missing file reads as empty."""
    path = root / FOLDER_NAME / DECISIONS_FILE
    try:
        refuse_symlink(path.parent)
        refuse_symlink(path)
        if not path.exists():
            return []
        data = open_regular_file(path, MAX_FILE_BYTES)
    except (SymlinkError, UnreadableFileError) as err:
        raise ProposalsError(_say(err)) from err
    return [
        _decision_from(
            parse_json_object(raw, f"{_shown(path)}:{number}", ProposalsError), path, number
        )
        for number, raw in enumerate(data.splitlines(), start=1)
        if raw.strip()
    ]


def append_decision(root: Path, decision: Decision) -> None:
    """Append one decision line to decisions.jsonl. Existing lines are never rewritten."""
    where = f"{_shown(root / FOLDER_NAME / DECISIONS_FILE)}"
    _validate_decision(decision, where)
    folder = root / FOLDER_NAME
    path = folder / DECISIONS_FILE
    try:
        refuse_symlink(folder)
        folder.mkdir(parents=True, exist_ok=True)
        refuse_symlink(path)
        line = json.dumps(_decision_record(decision), sort_keys=True) + "\n"
        append_line(path, line.encode("utf-8"), ProposalsError)
    except (SymlinkError, OSError) as err:
        raise ProposalsError(_say(err)) from err


def renamed_rule(rule: str, name: str) -> str:
    """The proposal's rule text with `name` as its id. Raises ProposalsError.

    Rebuilt as `forbid NAME <rest>`, then parsed back and compared with the original rule: only
    the id may differ, so the rule means exactly what the proposal proved.
    """
    if len(name) > MAX_NAME_CHARS or not RULE_NAME.fullmatch(name):
        raise ProposalsError(
            f"--name must be a rule id: letters, digits, _ . - (1 to {MAX_NAME_CHARS}, "
            "starting with a letter or _)"
        )
    invalid = ProposalsError(f"--name {name!r} does not make a valid rule")
    parts = rule.split(" ", 2)
    if len(parts) != 3:
        raise invalid
    rebuilt = f"{parts[0]} {name} {parts[2]}"
    try:
        (original,) = parse_rules(rule)
        (parsed,) = parse_rules(rebuilt)
    except ValueError as err:  # a rule that does not parse, or is not exactly one rule
        raise invalid from err
    if replace(parsed, rule_id=original.rule_id) != original:
        raise ProposalsError(f"--name {name!r} changes more than the rule id")
    return rebuilt


def decide_once(
    root: Path, decision: Decision, guard: Callable[[], None] | None = None
) -> tuple[Decision, bool]:
    """Record decision unless its id already has one; return (standing decision, written).

    Reading the state and appending happen under an exclusive flock on proposals/.decisions.lock,
    so of two concurrent decisions on one id only the first is written. `written` is True only for
    the call that appended, so a repeat by the same person is not mistaken for the first.
    guard, when given, runs under the same lock just before a new decision is appended; whatever
    it raises stops the append.
    """
    where = f"{_shown(root / FOLDER_NAME / DECISIONS_FILE)}"
    _validate_decision(decision, where)
    folder = root / FOLDER_NAME
    try:
        refuse_symlink(folder)
        folder.mkdir(parents=True, exist_ok=True)
        with exclusive_lock(folder / DECISIONS_LOCK):
            standing = next((made for made in read_decisions(root) if made.id == decision.id), None)
            if standing is not None:
                return standing, False
            if guard is not None:
                guard()
            append_decision(root, decision)
            return decision, True
    except (SymlinkError, OSError) as err:
        raise ProposalsError(_say(err)) from err


def verdicts_from(properties: Mapping[str, str]) -> tuple[tuple[str, Verdict], ...]:
    """Narrow a prover's property -> verdict map to the stored form. Raises ProposalsError."""
    return _verdicts(properties, "verification")


def decision_state(decisions: list[Decision], proposal_id: str) -> DecisionKind | None:
    """The first decision recorded for proposal_id, or None while it is open."""
    return next((made.decision for made in decisions if made.id == proposal_id), None)


def open_proposals(root: Path) -> list[Proposal]:
    """Proposals nobody has approved or rejected yet, sorted by id."""
    decided = {made.id for made in read_decisions(root)}
    return [found for found in read_proposals(root) if found.id not in decided]


# ---------------------------------------------------------------- writing


def _proposal_bytes(proposal: Proposal) -> bytes:
    return (json.dumps(_proposal_record(proposal), sort_keys=True, indent=2) + "\n").encode()


def _proposal_record(proposal: Proposal) -> dict[str, object]:
    record: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "id": proposal.id,
        "rule": proposal.rule,
        "source": proposal.source,
        "rules_sha256": proposal.rules_sha256,
        "pattern": {
            "kind": proposal.pattern.kind,
            "tool": proposal.pattern.tool,
            "before": proposal.pattern.before,
            "join": proposal.pattern.join,
            "bound": proposal.pattern.bound,
        },
        "evidence": {
            "sessions_with_target": proposal.evidence.sessions_with_target,
            "supporting": proposal.evidence.supporting,
            "contradicting": proposal.evidence.contradicting,
            "examples": list(proposal.evidence.examples),
        },
        "replay": {
            "sessions": proposal.replay.sessions,
            "newly_blocked": proposal.replay.newly_blocked,
            "clean_affected": proposal.replay.clean_affected,
            "blocked": [
                {"session": b.session, "seq": b.seq, "location": b.location}
                for b in proposal.replay.blocked
            ],
        },
        "prover": {
            "depth": proposal.prover.depth,
            "example_block": proposal.prover.example_block,
            "target_reachable": proposal.prover.target_reachable,
            "properties": dict(proposal.prover.properties),
        },
    }
    if proposal.sentence is not None:
        record["sentence"] = proposal.sentence
    return record


def _decision_record(decision: Decision) -> dict[str, object]:
    verification = None if decision.verification is None else dict(decision.verification)
    return {
        "schema_version": SCHEMA_VERSION,
        "id": decision.id,
        "proposal_sha256": decision.proposal_sha256,
        "rule": decision.rule,
        "decision": decision.decision,
        "who": decision.who,
        "when": decision.when,
        "note": decision.note,
        "verification": verification,
        "name": decision.name,
    }


def _validate_proposal(proposal: Proposal) -> None:
    """Refuse to write what read_proposals would refuse to read."""
    raw = _proposal_bytes(proposal)
    where = f"{FOLDER_NAME}/{proposal.id}.json"
    if len(raw) > MAX_FILE_BYTES:
        raise ProposalsError(f"{where}: proposal is over {MAX_FILE_BYTES} bytes")
    _proposal_from(parse_json_object(raw, where, ProposalsError), where, proposal.id)


def _validate_decision(decision: Decision, where: str) -> None:
    raw = json.dumps(_decision_record(decision)).encode()
    _decision_from(parse_json_object(raw, where, ProposalsError), Path(where), 0)


# ---------------------------------------------------------------- reading


def _read_proposal(path: Path) -> Proposal:
    try:
        data = open_regular_file(path, MAX_FILE_BYTES)
    except (SymlinkError, UnreadableFileError) as err:
        raise ProposalsError(_say(err)) from err
    where = _shown(path)
    record = parse_json_object(data, where, ProposalsError)
    return _proposal_from(record, where, path.stem)


def _expected_sentence(pattern: Pattern, where: str) -> str:
    try:
        return plain_sentence(pattern)
    except ValueError as err:
        raise ProposalsError(f"{where}: field 'pattern' is incomplete: {err}") from err


def _proposal_from(record: Mapping[str, object], where: str, stem: str) -> Proposal:
    _check_version(record, where)
    _only(record, where, _PROPOSAL_KEYS)
    proposal_id = _text(record, where, "id", MAX_TEXT_CHARS)
    if not SESSION_ID_PATTERN.fullmatch(proposal_id) or not _ID_KIND.fullmatch(proposal_id):
        raise ProposalsError(f"{where}: field 'id' is not a valid proposal id")
    if proposal_id != stem:
        raise ProposalsError(f"{where}: field 'id' does not match the file name")
    rule, parsed = _rule(record, where, proposal_id)
    source = _text(record, where, "source", MAX_TEXT_CHARS)
    pattern = _object(record, where, "pattern")
    evidence = _object(record, where, "evidence")
    replay = _object(record, where, "replay")
    prover = _object(record, where, "prover")
    sentence = None
    if record.get("sentence") is not None:
        sentence = _text(record, where, "sentence", MAX_TEXT_CHARS, allow_empty=False)
    built = _pattern(pattern, f"{where} pattern", proposal_id, parsed)
    if sentence is not None and sentence != _expected_sentence(built, where):
        raise ProposalsError(f"{where}: field 'sentence' does not match the pattern")
    return Proposal(
        id=proposal_id,
        rule=rule,
        source=source,
        sentence=sentence,
        pattern=built,
        evidence=_evidence(evidence, f"{where} evidence"),
        replay=_replay(replay, f"{where} replay"),
        prover=_prover(prover, f"{where} prover"),
        rules_sha256=_digest(record, where, "rules_sha256"),
    )


def _digest(record: Mapping[str, object], where: str, key: str) -> str:
    value = _text(record, where, key, MAX_TEXT_CHARS)
    if not _SHA256.fullmatch(value):
        raise ProposalsError(f"{where}: field '{key}' is not a SHA-256 digest")
    return value


def _rule(record: Mapping[str, object], where: str, proposal_id: str) -> tuple[str, Rule]:
    rule = _text(record, where, "rule", MAX_TEXT_CHARS)
    try:
        parsed = parse_rules(rule, where)
    except ValueError as err:
        raise ProposalsError(f"{where}: field 'rule' does not parse: {_shown(err)}") from err
    if len(parsed) != 1 or parsed[0].rule_id != proposal_id:
        raise ProposalsError(f"{where}: field 'rule' must be one rule whose id is the proposal id")
    if parsed[0].effect is not Effect.FORBID:
        raise ProposalsError(f"{where}: field 'rule' must be a forbid rule")
    return rule, parsed[0]


def _pattern(record: Mapping[str, object], where: str, proposal_id: str, rule: Rule) -> Pattern:
    _only(record, where, {"kind", "tool", "before", "join", "bound"})
    kind = _text(record, where, "kind", MAX_TEXT_CHARS)
    if not _is_pattern_kind(kind):
        raise ProposalsError(f"{where}: field 'kind' must be one of {', '.join(PATTERN_KINDS)}")
    if not proposal_id.startswith(f"learned-{kind}-"):
        raise ProposalsError(f"{where}: field 'kind' does not match the proposal id")
    tool = _name(_text(record, where, "tool", MAX_TEXT_CHARS), where, "tool")
    if tool != rule.tool:
        raise ProposalsError(f"{where}: field 'tool' is not the tool the rule guards")
    return Pattern(
        kind=kind,
        tool=tool,
        before=_optional_name(record, where, "before"),
        join=_optional_name(record, where, "join"),
        bound=_optional_int(record, where, "bound"),
    )


def _evidence(record: Mapping[str, object], where: str) -> Evidence:
    _only(record, where, {"sessions_with_target", "supporting", "contradicting", "examples"})
    examples = _list(record, where, "examples")
    return Evidence(
        sessions_with_target=_int(record, where, "sessions_with_target"),
        supporting=_int(record, where, "supporting"),
        contradicting=_int(record, where, "contradicting"),
        examples=tuple(_session_id(item, f"{where} examples") for item in examples),
    )


def _replay(record: Mapping[str, object], where: str) -> Replay:
    _only(record, where, {"sessions", "newly_blocked", "clean_affected", "blocked"})
    blocked = []
    for item in _list(record, where, "blocked"):
        if not isinstance(item, dict):
            raise ProposalsError(f"{where}: field 'blocked' must hold objects")
        _only(item, where, {"session", "seq", "location"})
        blocked.append(
            Blocked(
                session=_session_id(item.get("session"), f"{where} blocked"),
                seq=_int(item, where, "seq"),
                location=_text(item, where, "location", MAX_TEXT_CHARS),
            )
        )
    return Replay(
        sessions=_int(record, where, "sessions"),
        newly_blocked=_int(record, where, "newly_blocked"),
        clean_affected=_int(record, where, "clean_affected"),
        blocked=tuple(blocked),
    )


def _prover(record: Mapping[str, object], where: str) -> Prover:
    _only(record, where, {"depth", "example_block", "target_reachable", "properties"})
    return Prover(
        depth=_int(record, where, "depth"),
        example_block=_bool(record, where, "example_block"),
        target_reachable=_bool(record, where, "target_reachable"),
        properties=_verdicts(_object(record, where, "properties"), where),
    )


def _verdicts(record: Mapping[str, object], where: str) -> tuple[tuple[str, Verdict], ...]:
    if len(record) > MAX_PROPERTIES:
        raise ProposalsError(f"{where}: more than {MAX_PROPERTIES} properties")
    found: list[tuple[str, Verdict]] = []
    for key, value in sorted(record.items()):
        if not isinstance(value, str) or not _is_verdict(value):
            raise ProposalsError(
                f"{where}: property {display_value(key)!r} must be one of {', '.join(VERDICTS)}"
            )
        if len(key) > MAX_TEXT_CHARS or _has_unsafe(key):
            raise ProposalsError(f"{where}: a property id is not plain text")
        found.append((key, value))
    return tuple(found)


def _decision_from(record: Mapping[str, object], path: Path, number: int) -> Decision:
    where = f"{_shown(path)}:{number}" if number else _shown(path)
    _check_version(record, where)
    _only(record, where, _DECISION_KEYS)
    decision_id = _text(record, where, "id", MAX_TEXT_CHARS)
    if not _ID_KIND.fullmatch(decision_id):
        raise ProposalsError(f"{where}: field 'id' is not a valid proposal id")
    digest = _text(record, where, "proposal_sha256", MAX_TEXT_CHARS)
    if not _SHA256.fullmatch(digest):
        raise ProposalsError(f"{where}: field 'proposal_sha256' is not a SHA-256 digest")
    kind = _text(record, where, "decision", MAX_TEXT_CHARS)
    if not _is_decision_kind(kind):
        raise ProposalsError(
            f"{where}: field 'decision' must be one of {', '.join(DECISION_KINDS)}"
        )
    who = _text(record, where, "who", MAX_WHO_CHARS, allow_empty=False)
    when = _text(record, where, "when", MAX_TEXT_CHARS)
    if not _WHEN.fullmatch(when):
        raise ProposalsError(f"{where}: field 'when' must be a UTC time ending in Z")
    verification = None
    if record.get("verification") is not None:
        verification = _verdicts(_object(record, where, "verification"), where)
    return Decision(
        id=decision_id,
        proposal_sha256=digest,
        rule=_rule(record, where, decision_id)[0],
        decision=kind,
        who=who,
        when=when,
        note=_optional_text(record, where, "note", MAX_NOTE_CHARS),
        verification=verification,
        name=_optional_rule_name(record, where),
    )


# ---------------------------------------------------------------- field helpers


def _is_pattern_kind(value: str) -> TypeGuard[PatternKind]:
    return value in PATTERN_KINDS


def _is_verdict(value: str) -> TypeGuard[Verdict]:
    return value in VERDICTS


def _is_decision_kind(value: str) -> TypeGuard[DecisionKind]:
    return value in DECISION_KINDS


def _has_unsafe(text: str) -> bool:
    return any(is_unsafe_char(char) for char in text)


def _only(record: Mapping[str, object], where: str, allowed: set[str]) -> None:
    unknown = sorted(set(record) - allowed)
    if unknown:
        raise ProposalsError(f"{where}: unknown field {display_value(unknown[0])!r}")


def _name(value: str, where: str, key: str) -> str:
    if not _NAME.fullmatch(value):
        raise ProposalsError(f"{where}: field {key!r} is not a plain name")
    return value


def _check_version(record: Mapping[str, object], where: str) -> None:
    version = record.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise ProposalsError(
            f"{where}: schema_version must be {SCHEMA_VERSION}, got {_echo(version)}"
        )


def _text(
    record: Mapping[str, object],
    where: str,
    key: str,
    limit: int,
    allow_empty: bool = True,
) -> str:
    value = _get(record, where, key, str)
    if len(value) > limit:
        raise ProposalsError(f"{where}: field {key!r} is over {limit} characters")
    if _has_unsafe(value):
        raise ProposalsError(f"{where}: field {key!r} holds a control or bidi character")
    if not allow_empty and not value.strip():
        raise ProposalsError(f"{where}: field {key!r} is empty")
    return value


def _optional_rule_name(record: Mapping[str, object], where: str) -> str | None:
    name = _optional_text(record, where, "name", MAX_NAME_CHARS)
    if name is not None and not RULE_NAME.fullmatch(name):
        raise ProposalsError(f"{where}: field 'name' is not a valid rule id")
    return name


def _optional_text(
    record: Mapping[str, object], where: str, key: str, limit: int = MAX_TEXT_CHARS
) -> str | None:
    return None if record.get(key) is None else _text(record, where, key, limit)


def _int(record: Mapping[str, object], where: str, key: str) -> int:
    value = record.get(key)
    if type(value) is not int or not 0 <= value <= MAX_INT:
        raise ProposalsError(f"{where}: field {key!r} must be an integer from 0 to 2**31")
    return value


def _optional_name(record: Mapping[str, object], where: str, key: str) -> str | None:
    if record.get(key) is None:
        return None
    return _name(_text(record, where, key, MAX_TEXT_CHARS), where, key)


def _optional_int(record: Mapping[str, object], where: str, key: str) -> int | None:
    return None if record.get(key) is None else _int(record, where, key)


def _bool(record: Mapping[str, object], where: str, key: str) -> bool:
    return _get(record, where, key, bool)


def _object(record: Mapping[str, object], where: str, key: str) -> dict[str, object]:
    value = _get(record, where, key, dict)
    return {str(name): item for name, item in value.items()}


def _list(record: Mapping[str, object], where: str, key: str) -> list[object]:
    value = _get(record, where, key, list)
    if len(value) > MAX_LIST:
        raise ProposalsError(f"{where}: field {key!r} holds more than {MAX_LIST} items")
    return list(value)


def _session_id(value: object, where: str) -> str:
    if not isinstance(value, str) or not SESSION_ID_PATTERN.fullmatch(value):
        raise ProposalsError(f"{where}: {_echo(value)} is not a valid session id")
    return value


def _get(record: Mapping[str, object], where: str, key: str, kind: type[T]) -> T:
    value = record.get(key)
    if not isinstance(value, kind):
        raise ProposalsError(f"{where}: field {key!r} must be {kind.__name__}")
    return value


def _echo(value: object) -> str:
    text = display_value(repr(value))
    return text if len(text) <= _ECHO_CHARS else text[:_ECHO_CHARS] + "..."


def _shown(value: object) -> str:
    return clean_text(str(value))


def _say(err: Exception) -> str:
    return _shown(err)
