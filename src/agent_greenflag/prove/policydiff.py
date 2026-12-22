"""Bounded, solver-backed policy diff: `greenflag diff OLD NEW --prove`.

`compare_policies(old, new, tools, depth=..., timeout_s=...)` asks, under one tool model, whether
any session of up to `depth` calls is decided differently by the two rule sets. It runs two
independent searches, each by increasing sequence length:

- newly allowed: OLD denies the last call and NEW allows it;
- newly denied: OLD allows the last call and NEW denies it.

Every call before the last is allowed by both rule sets, so both look back over the same executed
events, with the same arguments, results, order and times. A call denied by either side never
runs, so it cannot be used to manufacture a later difference. The last call is the first
divergent decision; its result has not happened yet and is not part of the question.

Each direction ends as found (a witness the engine confirmed), absent (no difference within the
depth) or unknown (timeout, a solver that gave up, an encoding that refuses an input, or a witness
the engine did not confirm). Unknown is never absent. The overall answer is equivalent only when
both directions are absent, and then only under the model and to the depth searched.

Budget: one total timeout for the whole comparison. Searches run depth by depth, the shallower
direction first (newly allowed on a tie). Each search gets an equal share of the time left over
the searches still to run (both directions, every remaining depth), so neither a direction nor a
depth can starve the others, and time a search does not use passes to the ones after it. A
search that runs out of its share is retried once, after the other direction has gone as far as
it can, with an equal share of the time then left. Running out again makes the direction
unknown, stopped at the last depth it completed.

Confirmation: a witness counts only after `confirm_divergence` replays it through BuiltinEngine
with both rule sets: every earlier call allowed by both, the last denied by one and allowed by the
other. A prover bug is never reported as a difference.

`run_prove_diff(argv)` is the CLI (help text in agent_greenflag.cli_help, JSON in `to_json`).
Exit 0 bounded equivalence, 1 a fully classified difference, 2 invalid input or an incomplete
analysis (any direction unknown). Confirmed witnesses are printed even when the exit code is 2.
With --out, each confirmed witness is written as a schema 2 trace, `newly-allowed.jsonl` or
`newly-denied.jsonl`, and the file of a direction without one is deleted, so `greenflag replay`
on that folder shows only this run's examples. Nothing is written when the input is invalid.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hashlib
import json
import math
import os
import shlex
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import NoReturn

from agent_greenflag.engine.builtin import BuiltinEngine, args_json, clean_text, display_value
from agent_greenflag.model import Event, Verdict, history_at
from agent_greenflag.prove.check import (
    ASSUMPTION_NOTE,
    DEFAULT_DEPTH,
    DEFAULT_TIMEOUT_SECONDS,
    DEFAULT_TOOLS,
    MAX_DEPTH,
    MIN_DEPTH,
    WINDOW_NOTE,
)
from agent_greenflag.prove.solver import PLACEHOLDER_TS, Found, Unknown, find_divergence
from agent_greenflag.prove.tool_model import (
    ReferenceCheckError,
    ToolModel,
    ToolModelError,
    check_references,
    load_tools,
)
from agent_greenflag.rulediff import RuleChanges, compare
from agent_greenflag.rules import CallTest, Effect, Rule
from agent_greenflag.traces import write_events
from agent_greenflag.workspace import RuleLoadError, SymlinkError, load_rule_files, refuse_symlink

PROG = "greenflag diff"
EQUIVALENT_EXIT = 0
DIFFERENT_EXIT = 1
ERROR_EXIT = 2
JSON_SCHEMA_VERSION = 1
JSON_KIND = "greenflag-diff-prove"
FORMATS = ("human", "json")
PROVE_FLAG = "--prove"
WITNESS_REASON = "synthetic example from greenflag diff --prove"
SEQUENTIAL_NOTE = (
    "note: both rule sets are compared over one session under one tool model; each result is "
    "known to every later call, and the last call's result is not used."
)
_INCOMPLETE_HINT = "Raise --timeout or lower --depth when it ran out of time."
SYNTHETIC_NOTE = "note: the examples are synthetic: no traces were read."


class Direction(StrEnum):
    NEWLY_ALLOWED = "newly_allowed"
    NEWLY_DENIED = "newly_denied"


DIRECTIONS = (Direction.NEWLY_ALLOWED, Direction.NEWLY_DENIED)
_DIRECTION_TEXT = {
    Direction.NEWLY_ALLOWED: "newly allowed (OLD denies, NEW allows)",
    Direction.NEWLY_DENIED: "newly denied (OLD allows, NEW denies)",
}
_WITNESS_STEM = {
    Direction.NEWLY_ALLOWED: "newly-allowed",
    Direction.NEWLY_DENIED: "newly-denied",
}


class SearchStatus(StrEnum):
    FOUND = "found"
    ABSENT = "absent"
    UNKNOWN = "unknown"


class Overall(StrEnum):
    EQUIVALENT = "equivalent"
    MORE_PERMISSIVE = "more_permissive"
    LESS_PERMISSIVE = "less_permissive"
    MIXED = "mixed"
    INCOMPLETE = "incomplete"


_OVERALL_LABEL = {
    Overall.EQUIVALENT: "EQUIVALENT",
    Overall.MORE_PERMISSIVE: "MORE PERMISSIVE",
    Overall.LESS_PERMISSIVE: "LESS PERMISSIVE",
    Overall.MIXED: "MIXED",
    Overall.INCOMPLETE: "INCOMPLETE",
}


@dataclass(frozen=True, slots=True)
class Witness:
    """A confirmed first divergence: the events, and each rule set's engine verdict per event.

    Every event but the last is allowed by both. The last event has no result (it is the call
    being decided) and exactly one of its two verdicts is a denial.
    """

    events: tuple[Event, ...]
    old: tuple[Verdict, ...]
    new: tuple[Verdict, ...]


@dataclass(frozen=True, slots=True)
class DirectionResult:
    """How one direction's search ended. completed_depth is the longest length fully searched
    without a witness (for found, the witness length minus one). reason explains unknown."""

    direction: Direction
    status: SearchStatus
    completed_depth: int
    reason: str | None = None
    witness: Witness | None = None
    elapsed_s: float = 0.0


@dataclass(frozen=True, slots=True)
class PolicyComparison:
    depth: int
    timeout_s: float
    newly_allowed: DirectionResult
    newly_denied: DirectionResult
    elapsed_s: float

    @property
    def results(self) -> tuple[DirectionResult, DirectionResult]:
        return (self.newly_allowed, self.newly_denied)

    @property
    def overall(self) -> Overall:
        statuses = (self.newly_allowed.status, self.newly_denied.status)
        if SearchStatus.UNKNOWN in statuses:
            return Overall.INCOMPLETE
        more = self.newly_allowed.status is SearchStatus.FOUND
        less = self.newly_denied.status is SearchStatus.FOUND
        if more and less:
            return Overall.MIXED
        if more:
            return Overall.MORE_PERMISSIVE
        if less:
            return Overall.LESS_PERMISSIVE
        return Overall.EQUIVALENT


Searcher = Callable[
    [Sequence[Rule], Sequence[Rule], ToolModel, int, float, str], Found | Unknown | None
]


def _solver_search(
    denying: Sequence[Rule],
    allowing: Sequence[Rule],
    tools: ToolModel,
    steps: int,
    deadline: float,
    session: str,
) -> Found | Unknown | None:
    return find_divergence(
        denying, allowing, tools, steps=steps, deadline=deadline, session=session
    )


def compare_policies(
    old_rules: Sequence[Rule],
    new_rules: Sequence[Rule],
    tools: ToolModel,
    *,
    depth: int,
    timeout_s: float,
    search: Searcher = _solver_search,
    on_depth: Callable[[Direction, int], None] | None = None,
) -> PolicyComparison:
    """Search both directions to `depth` calls under one shared `timeout_s` budget.

    Pure apart from the clock: reads no files. The rules should already have passed
    check_references against `tools`. `search` is the solver by default; tests may replace it.
    `on_depth`, if given, is called before each search; its exceptions propagate.
    """
    if depth < MIN_DEPTH:
        raise ValueError(f"depth must be at least {MIN_DEPTH}, got {depth}")
    if not math.isfinite(timeout_s) or timeout_s < 0:
        raise ValueError(f"timeout_s must be finite and not negative, got {timeout_s}")
    started = time.monotonic()
    deadline = started + timeout_s
    sides = {
        Direction.NEWLY_ALLOWED: (old_rules, new_rules),
        Direction.NEWLY_DENIED: (new_rules, old_rules),
    }
    done: dict[Direction, DirectionResult] = {}
    completed = dict.fromkeys(DIRECTIONS, 0)
    spent = dict.fromkeys(DIRECTIONS, 0.0)
    deferred: set[Direction] = set()
    retried: set[tuple[Direction, int]] = set()
    while len(done) < len(DIRECTIONS):
        open_now = [d for d in DIRECTIONS if d not in done]
        ready = [d for d in open_now if d not in deferred] or open_now
        direction = min(ready, key=lambda d: (completed[d], DIRECTIONS.index(d)))
        deferred.discard(direction)
        steps = completed[direction] + 1
        if steps > depth:
            done[direction] = DirectionResult(
                direction, SearchStatus.ABSENT, depth, elapsed_s=spent[direction]
            )
            continue
        searches_left = sum(depth - completed[d] for d in open_now)
        share = max(0.0, deadline - time.monotonic()) / searches_left
        if on_depth is not None:
            on_depth(direction, steps)
        denying, allowing = sides[direction]
        began = time.monotonic()
        outcome = search(
            denying, allowing, tools, steps, began + share, f"diff-{_WITNESS_STEM[direction]}"
        )
        spent[direction] += time.monotonic() - began
        if outcome is None:
            completed[direction] = steps
        elif _retry(outcome, (direction, steps), retried, deadline):
            retried.add((direction, steps))
            deferred.add(direction)
        else:
            done[direction] = _ended(direction, outcome, old_rules, new_rules, completed, spent)
    return PolicyComparison(
        depth=depth,
        timeout_s=timeout_s,
        newly_allowed=done[Direction.NEWLY_ALLOWED],
        newly_denied=done[Direction.NEWLY_DENIED],
        elapsed_s=time.monotonic() - started,
    )


def _retry(
    outcome: Found | Unknown,
    search: tuple[Direction, int],
    retried: set[tuple[Direction, int]],
    deadline: float,
) -> bool:
    """A search that ran out of its share is tried once more, after the other direction has
    gone as deep as it can, with the time then left. A solver that gave up is not retried."""
    timed_out = isinstance(outcome, Unknown) and outcome.reason == "timeout"
    return timed_out and search not in retried and deadline - time.monotonic() > 0


def _ended(
    direction: Direction,
    outcome: Found | Unknown,
    old_rules: Sequence[Rule],
    new_rules: Sequence[Rule],
    completed: Mapping[Direction, int],
    spent: Mapping[Direction, float],
) -> DirectionResult:
    reached = completed[direction]
    elapsed = spent[direction]
    if isinstance(outcome, Unknown):
        return DirectionResult(
            direction, SearchStatus.UNKNOWN, reached, outcome.reason, elapsed_s=elapsed
        )
    events = as_witness_events(outcome.events, f"diff-{_WITNESS_STEM[direction]}")
    witness = confirm_divergence(old_rules, new_rules, events, direction)
    if witness is None:
        return DirectionResult(
            direction,
            SearchStatus.UNKNOWN,
            reached,
            "the example the solver found was not confirmed by the engine",
            elapsed_s=elapsed,
        )
    return DirectionResult(
        direction, SearchStatus.FOUND, reached, witness=witness, elapsed_s=elapsed
    )


def as_witness_events(events: Sequence[Event], session: str) -> tuple[Event, ...]:
    """The solver's events as a trace: each earlier result arrives right after its own call,
    and the last call has no result yet. Verdicts are placeholders until confirmation."""
    last = len(events) - 1
    found: list[Event] = []
    for position, event in enumerate(events):
        if position == last:
            found.append(dataclasses.replace(event, session=session, result=None))
        else:
            found.append(
                dataclasses.replace(
                    event, session=session, result_at=position + 1, result_ts=event.ts
                )
            )
    return tuple(found)


def confirm_divergence(
    old_rules: Sequence[Rule],
    new_rules: Sequence[Rule],
    events: Sequence[Event],
    direction: Direction,
) -> Witness | None:
    """Replay `events` through BuiltinEngine with both rule sets, each call at its own time.

    The witness holds when every call but the last is allowed by both and the last is denied by
    OLD and allowed by NEW (newly allowed), or the reverse (newly denied). Each call sees only the
    results that had arrived by then (model.history_at). Fails closed: None on any mismatch,
    empty events or an unexpected error.
    """
    if not events:
        return None
    try:
        old_engine = BuiltinEngine(old_rules)
        new_engine = BuiltinEngine(new_rules)
        history: list[Event] = []
        old_verdicts: list[Verdict] = []
        new_verdicts: list[Verdict] = []
        last = len(events) - 1
        for position, event in enumerate(events):
            seen = history_at(history, position)
            old = old_engine.evaluate(seen, event.call, now=event.ts)
            new = new_engine.evaluate(seen, event.call, now=event.ts)
            old_verdicts.append(old)
            new_verdicts.append(new)
            if position < last:
                if not (old.allowed and new.allowed):
                    return None
                history.append(dataclasses.replace(event, verdict=old))
        old, new = old_verdicts[-1], new_verdicts[-1]
        wanted = (False, True) if direction is Direction.NEWLY_ALLOWED else (True, False)
        if (old.allowed, new.allowed) != wanted:
            return None
        recorded = [
            dataclasses.replace(event, verdict=_recorded(old_verdicts[i], i == last))
            for i, event in enumerate(events)
        ]
        return Witness(tuple(recorded), tuple(old_verdicts), tuple(new_verdicts))
    except Exception:  # fail closed on odd input
        return None


def _recorded(old: Verdict, last: bool) -> Verdict:
    """The verdict a witness trace records: OLD's, as if it had been recorded under OLD."""
    label = "OLD denied" if not old.allowed else "allowed by both" if not last else "OLD allowed"
    return Verdict(old.allowed, old.rule_ids, f"{WITNESS_REASON}: {label}")


# ---- CLI -----------------------------------------------------------------------------------


class DiffProveError(Exception):
    """The comparison cannot run. The message is one line naming the problem and the path."""


class _ArgumentParser(argparse.ArgumentParser):
    """Reports a usage error as one line, not argparse's multi-line usage block."""

    def error(self, message: str) -> NoReturn:
        print(f"{PROG}: {clean_text(message)}", file=sys.stderr)
        raise SystemExit(ERROR_EXIT)


@dataclass(frozen=True, slots=True)
class _Side:
    path: str
    rules: tuple[Rule, ...]


def run_prove_diff(argv: Sequence[str]) -> int:
    """Run `greenflag diff OLD NEW --prove ...`. Returns the process exit code."""
    parsed = _parser().parse_args(list(argv))
    try:
        if not parsed.prove:
            raise DiffProveError("--tools, --depth, --timeout, --out and --format need --prove")
        if parsed.traces is not None:
            raise DiffProveError(
                "--prove searches synthetic sessions and reads no traces: drop --traces"
            )
        for option, value in (("--out", parsed.out), ("OLD", parsed.old), ("NEW", parsed.new)):
            _require_plain_path(option, value)
        depth = _parse_depth(parsed.depth)
        timeout_s = _parse_timeout(parsed.timeout)
        tools_path = Path(parsed.tools)
        tools, tools_hash = _load_model(tools_path)
        old = _load_side("OLD", parsed.old, tools)
        new = _load_side("NEW", parsed.new, tools)
        changes = _rule_changes(old, new)
        comparison = compare_policies(
            old.rules, new.rules, tools, depth=depth, timeout_s=timeout_s, on_depth=_progress()
        )
        written = _update_out(parsed.out, comparison)
    except DiffProveError as err:
        print(f"{PROG}: {clean_text(str(err))}", file=sys.stderr)
        return ERROR_EXIT
    except Exception as err:  # safety net: an unexpected failure must never read as equivalent
        print(f"{PROG}: unexpected error {type(err).__name__}", file=sys.stderr)
        return ERROR_EXIT
    windowed = _uses_windows([*old.rules, *new.rules])
    context = _Context(old, new, tools_path, tools_hash, parsed.out, windowed)
    if parsed.format == "json":
        print(json.dumps(to_json(comparison, changes, context, written), sort_keys=True))
    else:
        for line in format_human(comparison, changes, context, written):
            print(line)
    return exit_code(comparison)


def exit_code(comparison: PolicyComparison) -> int:
    match comparison.overall:
        case Overall.EQUIVALENT:
            return EQUIVALENT_EXIT
        case Overall.INCOMPLETE:
            return ERROR_EXIT
        case _:
            return DIFFERENT_EXIT


def _parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog=PROG,
        allow_abbrev=False,
        description="Compare two rule sets over every session up to a depth, under a tool model.",
    )
    parser.add_argument("old", metavar="OLD", help="the current rules: a .dw file or a folder")
    parser.add_argument("new", metavar="NEW", help="the changed rules: a .dw file or a folder")
    parser.add_argument(PROVE_FLAG, action="store_true", help="search with the solver")
    parser.add_argument("--tools", default=str(DEFAULT_TOOLS), help="the tool model file")
    parser.add_argument("--depth", default=str(DEFAULT_DEPTH))
    parser.add_argument("--timeout", default=str(DEFAULT_TIMEOUT_SECONDS))
    parser.add_argument("--out", default=None, help="folder for the witness traces")
    parser.add_argument("--format", choices=FORMATS, default="human")
    parser.add_argument("--traces", default=None, help=argparse.SUPPRESS)
    return parser


def _require_plain_path(option: str, value: str | None) -> None:
    """Refuse a path the report would have to alter: it is echoed in the `replay it:` lines."""
    if value is not None and clean_text(value) != value:
        raise DiffProveError(
            f"{option} must not contain control, bidi or repeated space characters"
        )


def _parse_depth(text: str) -> int:
    try:
        depth = int(text)
    except ValueError:
        depth = MIN_DEPTH - 1
    if not MIN_DEPTH <= depth <= MAX_DEPTH:
        raise DiffProveError(f"depth must be {MIN_DEPTH} to {MAX_DEPTH}, got {display_value(text)}")
    return depth


def _parse_timeout(text: str) -> float:
    try:
        seconds = float(text)
    except ValueError:
        seconds = math.nan
    if not math.isfinite(seconds) or seconds <= 0:
        raise DiffProveError(
            f"timeout must be a positive number of seconds, got {display_value(text)}"
        )
    return seconds


def _load_model(path: Path) -> tuple[ToolModel, str]:
    """The tool model and the SHA-256 of the file it was read from (the model's identity)."""
    if not path.exists() and not path.is_symlink():
        raise DiffProveError(f"{path} not found. Pass --tools PATH.")
    try:
        tools = load_tools(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except ToolModelError as err:
        raise DiffProveError(str(err)) from err
    except OSError as err:
        raise DiffProveError(f"cannot read {path}: {err.strerror or type(err).__name__}") from err
    return tools, digest


def _load_side(label: str, text: str, tools: ToolModel) -> _Side:
    """Every rule of one side, each name checked against the tool model."""
    path = Path(text)
    try:
        refuse_symlink(path)
    except SymlinkError as err:
        raise DiffProveError(f"refusing symlinked rules {err.path}") from err
    try:
        by_file = load_rule_files(path)
    except RuleLoadError as err:
        raise DiffProveError(f"{label}: {err}") from err
    try:
        for file_path, rules in by_file:
            check_references(tools, rules, (), file_path, file_path)
    except ReferenceCheckError as err:
        raise DiffProveError(f"{label}: {err}") from err
    return _Side(text, tuple(rule for _, rules in by_file for rule in rules))


def _rule_changes(old: _Side, new: _Side) -> RuleChanges:
    try:
        return compare(old.rules, new.rules, {}).rules
    except ValueError as err:
        raise DiffProveError(str(err)) from err


def _progress() -> Callable[[Direction, int], None]:
    """Tell stderr which search is starting, once the comparison has run past one second."""
    started = time.monotonic()

    def show(direction: Direction, steps: int) -> None:
        if time.monotonic() - started >= 1.0:
            print(f"{_WITNESS_STEM[direction]}: depth {steps}...", file=sys.stderr)

    return show


def _uses_windows(rules: Sequence[Rule]) -> bool:
    return any(
        not isinstance(c, CallTest) and c.window is not None
        for rule in rules
        if rule.effect is Effect.FORBID
        for c in rule.conditions
    )


# ---- witness files ------------------------------------------------------------------------


def _update_out(out: str | None, comparison: PolicyComparison) -> dict[Direction, Path]:
    """Write each confirmed witness to `<out>/<newly-allowed|newly-denied>.jsonl` and delete the
    file of any direction without one, so a stale witness is never shown as current."""
    if out is None:
        return {}
    folder = Path(out)
    written: dict[Direction, Path] = {}
    try:
        refuse_symlink(folder)
        if folder.exists() and not folder.is_dir():
            raise DiffProveError(f"--out {folder} is not a folder")
        for result in comparison.results:
            target = folder / f"{_WITNESS_STEM[result.direction]}.jsonl"
            refuse_symlink(target)
            if result.witness is None:
                if target.is_dir():
                    raise DiffProveError(f"{target} is a folder, not a witness file")
                target.unlink(missing_ok=True)
            else:
                _write_atomically(folder, target, result.witness.events)
                written[result.direction] = target
    except SymlinkError as err:
        raise DiffProveError(f"refusing symlinked witness path {err.path}") from err
    except OSError as err:
        raise DiffProveError(
            f"cannot update {folder}: {err.strerror or type(err).__name__}"
        ) from err
    return written


def _write_atomically(folder: Path, target: Path, events: Sequence[Event]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=folder, prefix=f".{target.stem}-", suffix=".tmp")
    os.close(fd)
    temp = Path(temp_name)
    try:
        write_events(temp, events)
        os.replace(temp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            temp.unlink()
        raise


# ---- reports ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Context:
    old: _Side
    new: _Side
    tools_path: Path
    tools_hash: str
    out: str | None
    windowed: bool


def _calls(n: int) -> str:
    return f"{n} call" if n == 1 else f"{n} calls"


def _outcome(verdict: Verdict) -> str:
    if verdict.allowed:
        return "allowed"
    return f"denied ({', '.join(clean_text(r) for r in verdict.rule_ids)})"


def _result_text(result: object) -> str:
    if result is None:
        return ""
    if isinstance(result, Mapping):
        return f" -> {args_json(result)}"
    return f" -> {display_value(result)}"


def _direction_lines(
    result: DirectionResult, depth: int, written: Mapping[Direction, Path]
) -> list[str]:
    head = _DIRECTION_TEXT[result.direction]
    witness = result.witness
    if witness is None and result.status is SearchStatus.ABSENT:
        return [f"{head}: none within depth {depth} ({result.elapsed_s:.1f} s)"]
    if witness is None:
        reason = clean_text(result.reason or "unknown")
        return [f"{head}: UNKNOWN, completed depth {result.completed_depth} of {depth} ({reason})"]
    lines = [
        f"{head}: FOUND, synthetic example in {_calls(len(witness.events))}, "
        "confirmed by both rule sets"
    ]
    for number, event in enumerate(witness.events, start=1):
        old, new = witness.old[number - 1], witness.new[number - 1]
        when = "" if event.ts == PLACEHOLDER_TS else f" at {display_value(event.ts)}"
        lines.append(
            f"  {number}. {display_value(event.call.tool)} {args_json(event.call.args)}"
            f"{_result_text(event.result)}{when}  old={_outcome(old)} new={_outcome(new)}"
        )
    path = written.get(result.direction)
    if path is not None:
        lines.append(f"  trace: {clean_text(str(path))}")
    return lines


def format_human(
    comparison: PolicyComparison,
    changes: RuleChanges,
    context: _Context,
    written: Mapping[Direction, Path],
) -> list[str]:
    """The stdout lines of a human report."""
    depth = comparison.depth
    model = clean_text(str(context.tools_path))
    lines = [
        f"model: {model} sha256:{context.tools_hash[:12]}, depth {depth}, "
        f"timeout {comparison.timeout_s:g} s shared by both directions",
    ]
    for result in comparison.results:
        lines += _direction_lines(result, depth, written)
    lines += [f"rule added: {clean_text(rule_id)}" for rule_id in changes.added]
    lines += [f"rule removed: {clean_text(rule_id)}" for rule_id in changes.removed]
    lines += [f"rule changed: {clean_text(rule_id)}" for rule_id in changes.changed]
    lines.append(_summary(comparison, model))
    if written and context.out is not None:
        out_text = shlex.quote(context.out.rstrip("/") + "/")
        for label, side in (("OLD", context.old), ("NEW", context.new)):
            lines.append(
                f"replay it against {label}: greenflag replay {out_text} "
                f"--rules {shlex.quote(_rules_arg(side.path))}"
            )
    lines.append(SEQUENTIAL_NOTE)
    lines.append(ASSUMPTION_NOTE)
    if context.windowed:
        lines.append(WINDOW_NOTE)
    lines.append(SYNTHETIC_NOTE)
    return lines


def _rules_arg(path: str) -> str:
    return path.rstrip("/") + "/" if Path(path).is_dir() else path


def _summary(comparison: PolicyComparison, model: str) -> str:
    depth = comparison.depth
    overall = comparison.overall
    label = _OVERALL_LABEL[overall]
    bound = f"within depth {depth} under the {model} model"
    match overall:
        case Overall.EQUIVALENT:
            return (
                f"{label} {bound}: no session of up to {_calls(depth)} is decided differently. "
                "Not a proof beyond that."
            )
        case Overall.INCOMPLETE:
            open_names = ", ".join(
                _WITNESS_STEM[r.direction]
                for r in comparison.results
                if r.status is SearchStatus.UNKNOWN
            )
            kept = any(r.status is SearchStatus.FOUND for r in comparison.results)
            stands = " The confirmed example above stands." if kept else ""
            return f"{label} {bound}: {open_names} not decided.{stands} {_INCOMPLETE_HINT}"
        case _:
            return f"{label} {bound}"


def _verdict_json(verdict: Verdict) -> dict[str, object]:
    return {"allowed": verdict.allowed, "rule_ids": list(verdict.rule_ids)}


def _direction_json(
    result: DirectionResult, written: Mapping[Direction, Path]
) -> dict[str, object]:
    found: dict[str, object] = {
        "status": result.status.value,
        "completed_depth": result.completed_depth,
        "reason": result.reason,
        "elapsed_s": round(result.elapsed_s, 3),
        "witness": None,
    }
    if result.witness is not None:
        path = written.get(result.direction)
        found["witness"] = {
            "calls": [
                {
                    "tool": event.call.tool,
                    "args": dict(event.call.args),
                    "result": event.result,
                    "ts": None if event.ts == PLACEHOLDER_TS else event.ts,
                    "old": _verdict_json(old),
                    "new": _verdict_json(new),
                }
                for event, old, new in zip(
                    result.witness.events, result.witness.old, result.witness.new, strict=True
                )
            ],
            "file": None if path is None else str(path),
        }
    return found


def to_json(
    comparison: PolicyComparison,
    changes: RuleChanges,
    context: _Context,
    written: Mapping[Direction, Path],
) -> dict[str, object]:
    """The versioned JSON report. Statuses: overall and per direction (see DirectionResult)."""
    notes = [SEQUENTIAL_NOTE, ASSUMPTION_NOTE]
    if context.windowed:
        notes.append(WINDOW_NOTE)
    return {
        "schema_version": JSON_SCHEMA_VERSION,
        "kind": JSON_KIND,
        "old": context.old.path,
        "new": context.new.path,
        "model": {"path": str(context.tools_path), "sha256": context.tools_hash},
        "depth": comparison.depth,
        "timeout_s": comparison.timeout_s,
        "elapsed_s": round(comparison.elapsed_s, 3),
        "status": comparison.overall.value,
        "exit_code": exit_code(comparison),
        "directions": {
            result.direction.value: _direction_json(result, written)
            for result in comparison.results
        },
        "rules": {
            "added": list(changes.added),
            "removed": list(changes.removed),
            "changed": list(changes.changed),
        },
        "assumptions": [note.removeprefix("note: ") for note in notes],
    }
