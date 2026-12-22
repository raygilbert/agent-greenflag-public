"""`greenflag learn`: mine candidate rules from recorded traces, verify each, write proposals.

Steps: read inputs and every trace (nothing is written before all of them read), mine, drop
candidates a person already decided, keep the first 10 by rule id, verify them, then write one
proposals/<id>.json per verified rule and print a short block for each. The cap of 10 applies to
the sorted candidates before verification, so a dropped one does not let an 11th in. A candidate
that fails verification is counted by reason on one stderr line. When the prover ran out of time
on any of them, a second line says that a larger --timeout may verify it.

Each file is written atomically, but the writes are one by one: if the k-th write fails, learn
exits 2 and the k-1 proposals already written stay. Exit 0 on success (also with no proposals),
2 when learn cannot run.

The prover is reached only through learn.verify (tests/test_architecture.py rule 5). Trace and
rule text is untrusted, so everything echoed goes through clean_text.
"""

from __future__ import annotations

import argparse
import math
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from agent_greenflag.engine.builtin import clean_text
from agent_greenflag.learn.interventions import InterventionsError, incident_sessions
from agent_greenflag.learn.mine import Candidate, mine_count_caps, mine_precedes
from agent_greenflag.learn.proposals import (
    FOLDER_NAME,
    MAX_LIST,
    Blocked,
    Evidence,
    Pattern,
    Proposal,
    ProposalsError,
    Prover,
    Replay,
    Verdict,
    decision_state,
    plain_sentence,
    precedence_note,
    read_decisions,
    with_article,
    write_proposal,
)
from agent_greenflag.learn.verify import (
    DEFAULT_DEPTH,
    DEFAULT_TIMEOUT_SECONDS,
    PROVER_UNKNOWN,
    BlockedSession,
    InputsError,
    VerifyResult,
    load_verify_inputs,
    verify_candidate,
)
from agent_greenflag.model import Event
from agent_greenflag.replay import ReplayError, read_sessions
from agent_greenflag.workspace import DEFAULT_RULES, RuleLoadError, rules_digest

OK_EXIT = 0
ERROR_EXIT = 2
MAX_PROPOSALS_PER_RUN = 10
MIN_DEPTH = 1
MAX_DEPTH = 32
DEFAULT_TRACES_ARG = "traces"
PROVED: Verdict = "proved"  # a verified rule has every property proved
DEFAULT_PROPERTIES = Path("properties.yaml")
DEFAULT_TOOLS = Path("tools.yaml")


class LearnError(Exception):
    """Learn cannot run. The message is the one stderr line, without the command prefix."""


@dataclass(frozen=True, slots=True)
class _Session:
    """One trace file: its name (file stem) and its events, one per line."""

    name: str
    events: list[Event]


def run_learn(argv: Sequence[str]) -> int:
    """Run `greenflag learn` with the arguments after `learn`. Returns the process exit code."""
    parsed = _parser().parse_args(list(argv))
    try:
        return _learn(parsed)
    except (
        LearnError,
        RuleLoadError,
        ReplayError,
        InputsError,
        InterventionsError,
        ProposalsError,
    ) as err:
        _fail(str(err))
    except Exception as err:  # RecursionError and MemoryError too: never a traceback
        _fail(f"unexpected error {type(err).__name__}")
    return ERROR_EXIT


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="greenflag learn",
        allow_abbrev=False,
        description="Propose rules the traces suggest, each verified before it is written.",
    )
    parser.add_argument(
        "traces",
        metavar="TRACES",
        nargs="?",
        default=DEFAULT_TRACES_ARG,
        help="folder of <session>.jsonl trace files (default: traces/)",
    )
    parser.add_argument(
        "--rules",
        default=str(DEFAULT_RULES),
        help="a .dw rule file, or a folder of them (default: rules/)",
    )
    parser.add_argument("--properties", default=str(DEFAULT_PROPERTIES), help="the properties file")
    parser.add_argument("--tools", default=str(DEFAULT_TOOLS), help="the tool model file")
    parser.add_argument(
        "--depth",
        type=int,
        default=DEFAULT_DEPTH,
        help=f"calls to search, {MIN_DEPTH} to {MAX_DEPTH}",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="seconds per candidate, shared by its prover calls",
    )
    parser.add_argument(
        "--out", default=FOLDER_NAME, help=f"the proposals folder, named {FOLDER_NAME}"
    )
    return parser


def _fail(message: str) -> None:
    print(f"greenflag learn: {clean_text(message)}", file=sys.stderr)


def _learn(parsed: argparse.Namespace) -> int:
    depth: int = parsed.depth
    timeout_s: float = parsed.timeout
    _check_budget(depth, timeout_s)
    out = Path(parsed.out)
    if out.name != FOLDER_NAME:
        raise LearnError(f"--out must be a folder named {FOLDER_NAME}")
    inputs = load_verify_inputs(Path(parsed.rules), Path(parsed.properties), Path(parsed.tools))
    if not Path(parsed.rules).is_dir():
        raise LearnError("learn needs a rules folder, not a single file")
    sessions = [_Session(name, events) for name, events in read_sessions(parsed.traces)]
    folder = clean_text(parsed.traces).rstrip("/")
    rules_sha256 = rules_digest(Path(parsed.rules))
    root = Path.cwd()
    store = out.parent
    incidents = incident_sessions(root)
    decisions = read_decisions(store)
    event_lists = [session.events for session in sessions]
    modeled = {spec.name for spec in inputs.tools.tools}
    mined = [
        *mine_precedes(event_lists, incidents, modeled),
        *mine_count_caps(event_lists, incidents, modeled),
    ]
    candidates = sorted(
        (found for found in mined if decision_state(decisions, found.rule_id) is None),
        key=lambda found: found.rule_id,
    )[:MAX_PROPOSALS_PER_RUN]
    dropped: Counter[str] = Counter()
    proposals: list[Proposal] = []
    for candidate in candidates:
        result = verify_candidate(
            candidate, inputs, event_lists, incidents, depth=depth, timeout_s=timeout_s
        )
        if result.ok:
            proposals.append(_proposal(candidate, result, sessions, folder, rules_sha256))
        else:
            dropped[result.reason or "unknown"] += 1
    for proposal in proposals:
        write_proposal(store, proposal)
    _report_drops(dropped)
    _report_marked_sessions(incidents, sessions)
    _print_proposals(proposals)
    return OK_EXIT


def _check_budget(depth: int, timeout_s: float) -> None:
    if not MIN_DEPTH <= depth <= MAX_DEPTH:
        raise LearnError(f"depth must be {MIN_DEPTH} to {MAX_DEPTH}, got {depth}")
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise LearnError(f"timeout must be a positive number of seconds, got {timeout_s}")


def _report_drops(dropped: Counter[str]) -> None:
    if not dropped:
        return
    parts = ", ".join(f"{reason} {count}" for reason, count in sorted(dropped.items()))
    noun = "candidate" if sum(dropped.values()) == 1 else "candidates"
    print(f"dropped {sum(dropped.values())} {noun}: {parts}", file=sys.stderr)
    if dropped[PROVER_UNKNOWN]:
        print(
            f"{PROVER_UNKNOWN}: the prover ran out of time; a larger --timeout may verify it",
            file=sys.stderr,
        )


def _report_marked_sessions(incidents: frozenset[str], sessions: Sequence[_Session]) -> None:
    """Say how many traces are marked incidents. Mining and replay leave those out of the clean
    evidence. Reversed and overridden marks are not read by learn, so they are not counted."""
    marked = sum(1 for session in sessions if session.name in incidents)
    if marked:
        noun, verb = ("session", "is") if marked == 1 else ("sessions", "are")
        print(
            f"{marked} {noun} marked as incidents in interventions.jsonl {verb} "
            "not used as clean evidence"
        )


def _proposal(
    candidate: Candidate,
    result: VerifyResult,
    sessions: Sequence[_Session],
    folder: str,
    rules_sha256: str,
) -> Proposal:
    summary = result.replay
    pattern = Pattern(
        kind=candidate.kind,
        tool=candidate.tool,
        before=candidate.required_tool,
        join=candidate.join_arg,
        bound=candidate.ceiling,
    )
    return Proposal(
        id=candidate.rule_id,
        rule=candidate.rule,
        pattern=pattern,
        evidence=Evidence(
            sessions_with_target=candidate.sessions_with_target,
            supporting=candidate.supporting,
            contradicting=candidate.contradicting,
            examples=candidate.examples,
        ),
        replay=Replay(
            sessions=summary.sessions,
            newly_blocked=len(summary.newly_blocked),
            clean_affected=summary.normal_newly_blocked,
            blocked=tuple(
                _blocked(found, sessions, folder) for found in summary.newly_blocked[:MAX_LIST]
            ),
        ),
        prover=Prover(
            depth=result.depth,
            example_block=bool(result.example_block),
            target_reachable=result.target_reachable,
            properties=tuple((prop_id, PROVED) for prop_id in result.properties),
        ),
        rules_sha256=rules_sha256,
        source="miner",
        sentence=plain_sentence(pattern),
    )


def _blocked(found: BlockedSession, sessions: Sequence[_Session], folder: str) -> Blocked:
    """The blocked call as `<folder>/<file>.jsonl:<line>`, from the position verify carried."""
    name = sessions[found.source].name
    return Blocked(found.session, found.seq, f"{folder}/{name}.jsonl:{found.position}")


def _print_proposals(proposals: Sequence[Proposal]) -> None:
    if not proposals:
        print("No new proposals.")
        return
    for proposal in proposals:
        print(_block(proposal))
    print(f"{_count_proposals(len(proposals))} written to {FOLDER_NAME}/")


def _count_proposals(count: int) -> str:
    return f"{count} proposal{'' if count == 1 else 's'}"


def _block(proposal: Proposal) -> str:
    """The lines for one proposal. The id appears once: on its own line, not in the forbid line."""
    evidence = proposal.evidence
    lines = [
        clean_text(proposal.id),
        *([f"  {clean_text(proposal.sentence)}"] if proposal.sentence else []),
        f"  {clean_text(proposal.rule)}",
        f"  held in {evidence.supporting} of {evidence.sessions_with_target} sessions "
        f"with {with_article(clean_text(proposal.pattern.tool))}",
        f"  replay: {proposal.replay.sessions} sessions, "
        f"{proposal.replay.newly_blocked} newly blocked, "
        f"{proposal.replay.clean_affected} clean sessions affected",
    ]
    if note := precedence_note(proposal.pattern):
        lines.append(f"  {note}")
    lines += [
        f"  would have blocked: {clean_text(found.location)}" for found in proposal.replay.blocked
    ]
    lines.append("  checks:")
    lines += [
        f"    {verdict} {clean_text(prop_id)}" for prop_id, verdict in proposal.prover.properties
    ]
    return "\n".join(lines)
