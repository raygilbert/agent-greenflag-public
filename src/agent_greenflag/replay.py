"""Replay: run past sessions through the current rules and list the calls that would be blocked.

`greenflag replay [TRACES] [--rules PATH]` reads every <session>.jsonl under TRACES and runs each
session's events in file order through the rule engine. The history for each call holds only the
events this replay allowed earlier in that session, the same look-back the live gate uses: a
denied call never ran, so it is left out. Recorded verdicts are never an input to a decision.
They are only compared, to report whether the live gate allowed the first blocked call and
whether the session had any recorded denial.

Each blocked session is reported once, with its first blocked event and the count of blocked
events. Clean sessions are not printed.

Output, one block per blocked session, sorted by session id, then one summary line:
    BLOCKED <session> seq=<n> tool=<tool> args=<json> rule=<ids> blocked=<count>
    recorded=<allowed|denied>
      reason: <the denial reason, as the live gate would show it>
    <n> session(s), <n> would be blocked, <n> clean session(s) affected[, <n> imported]

A clean session has no recorded denial and is not labelled an incident in interventions.jsonl
(read from the current folder). A clean session affected is a clean session that the
current rules would block. An imported session (every event carries the importer's reason, see
agent_greenflag.model.IMPORTED_REASON) is never a clean session affected, even when it is blocked.
The
", <n> imported" part appears only when at least one session is imported. The summary line echoes
counts only, never session ids or trace text.

Exit codes: 0 no session would be blocked, 1 at least one would be blocked, 2 the replay could
not run. A clean session that is denied is one kind of blocked session, so it exits 1 with no
separate rule. Exit 2 covers a missing or empty folder, a trace that cannot be read (named by file
and line), rules that do not load, and an engine error. A corrupt trace is never clean: the replay
stops, so exit 0 means every trace was read. Exit 2 prints no summary line.

Reads only. Nothing under TRACES is written. Core-adjacent: imports no gate or cli code
(tests/test_architecture.py). Values echoed from traces go through engine.builtin.display_value.
A trace being appended by a live hook may end in a partial line, which exits 2 until it completes.
"""

from __future__ import annotations

import argparse
import dataclasses
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from agent_greenflag.engine import RuleEngine
from agent_greenflag.engine.builtin import args_json, clean_text, display_value
from agent_greenflag.model import IMPORTED_REASON, Call, Event, Verdict, history_at
from agent_greenflag.traces import TraceFormatError, read_events
from agent_greenflag.workspace import (
    DEFAULT_RULES,
    DEFAULT_TRACES,
    SESSION_ID_PATTERN,
    RuleLoadError,
    SymlinkError,
    load_builtin_engine,
    refuse_symlink,
)

IncidentLoader = Callable[[], frozenset[str]]
ALLOWED_EXIT = 0
BLOCKED_EXIT = 1
ERROR_EXIT = 2
TRACE_SUFFIX = ".jsonl"


class ReplayError(Exception):
    """The replay cannot run, so no session is judged clean. The message is the reason."""


@dataclass(frozen=True, slots=True)
class BlockedEvent:
    """The first event in a session that the current rules would block.

    position is its 1-based place in the session's events: the line in a one-event-per-line trace.
    """

    position: int
    seq: int
    call: Call
    verdict: Verdict
    recorded_allowed: bool


@dataclass(frozen=True, slots=True)
class SessionReplay:
    """The replay result for one session. first_block is None when no event would be blocked.

    recorded_clean is True when the live gate allowed every event in the session. imported is
    True when the session has events and every one carries exactly the importer's reason. Both
    are report-only facts: they never change a replayed verdict.
    """

    session: str
    event_count: int
    blocked_count: int
    first_block: BlockedEvent | None
    recorded_clean: bool
    imported: bool

    @property
    def would_be_blocked(self) -> bool:
        return self.first_block is not None


@dataclass(frozen=True, slots=True)
class ReplayReport:
    """The replay result for a traces folder. sessions is sorted by session id."""

    sessions: tuple[SessionReplay, ...]
    incidents: frozenset[str] = frozenset()

    @property
    def blocked(self) -> tuple[SessionReplay, ...]:
        return tuple(session for session in self.sessions if session.would_be_blocked)

    @property
    def clean_affected(self) -> tuple[SessionReplay, ...]:
        """Clean sessions that the current rules would block.

        Clean means no recorded denial, not imported, and not labelled an incident by a person.
        """
        return tuple(
            session
            for session in self.blocked
            if session.recorded_clean
            and not session.imported
            and session.session not in self.incidents
        )

    @property
    def imported_count(self) -> int:
        """Imported sessions, blocked or not."""
        return sum(1 for session in self.sessions if session.imported)


def replay_session(session: str, events: Sequence[Event], engine: RuleEngine) -> SessionReplay:
    """Re-decide one session's events in order. The result depends only on calls, results and
    event times (times matter only to `within` rules).

    Each event is decided at its own `ts`, with the replayed verdicts of the events before it and
    only the results that had arrived by then (model.history_at).
    The recorded verdict is read only to fill recorded_allowed on the first blocked event, and
    recorded_clean and imported for the whole session. None of these feeds a decision.
    """
    replayed: list[Event] = []
    blocked_count = 0
    first_block: BlockedEvent | None = None
    for position, event in enumerate(events, start=1):
        try:
            seen = history_at(replayed, position - 1)
            verdict = (
                Verdict(False, (), f"denied: {event.input_error}")
                if event.input_error
                else engine.evaluate(seen, event.call, now=event.ts)
            )
        except Exception as err:
            raise ReplayError(
                f"cannot replay session {display_value(session)} at seq {event.seq}: "
                f"engine error {type(err).__name__}"
            ) from err
        replayed.append(dataclasses.replace(event, verdict=verdict))
        if verdict.allowed:
            continue
        blocked_count += 1
        if first_block is None:
            first_block = BlockedEvent(
                position=position,
                seq=event.seq,
                call=event.call,
                verdict=verdict,
                recorded_allowed=event.verdict.allowed,
            )
    return SessionReplay(
        session=session,
        event_count=len(events),
        blocked_count=blocked_count,
        first_block=first_block,
        recorded_clean=all(event.verdict.allowed for event in events),
        imported=_is_imported(events),
    )


def _is_imported(events: Sequence[Event]) -> bool:
    """True only when there is at least one event and every reason is exactly the import reason.

    Trace text is untrusted, so the match is exact equality, not a prefix or substring test.
    """
    return bool(events) and all(event.verdict.reason == IMPORTED_REASON for event in events)


def _no_incidents() -> frozenset[str]:
    return frozenset()


def replay_folder(
    traces: str, rules: str, load_incidents: IncidentLoader = _no_incidents
) -> ReplayReport:
    """Read every session under the traces folder, then replay each one against the rules.

    traces and rules are the paths as the user typed them, so error messages echo them exactly.
    All traces are read before the rules load, so a corrupt trace is named even without rules.
    load_incidents returns the ids of sessions a person labelled as incidents: they are never
    clean. It runs after the traces are read, so a missing folder is reported first, and it
    raises ReplayError when the labels cannot be read.
    """
    sessions = read_sessions(traces)
    incidents = load_incidents()
    engine = _load_engine(rules)
    return ReplayReport(
        sessions=tuple(replay_session(name, events, engine) for name, events in sessions),
        incidents=incidents,
    )


def read_sessions(traces: str) -> list[tuple[str, list[Event]]]:
    """Read every <session>.jsonl under the traces folder, sorted by session. Raises ReplayError."""
    folder = Path(traces)
    shown = display_value(traces)
    if not folder.exists():
        raise ReplayError(f"traces folder not found: {shown}")
    if not folder.is_dir():
        raise ReplayError(f"traces path is not a folder: {shown}")
    files = sorted(folder.glob(f"*{TRACE_SUFFIX}"), key=lambda path: path.stem)
    if not files:
        raise ReplayError(f"no traces found in {shown}")
    for path in files:
        _check_trace_file(path)
    return [(path.stem, _read_trace(path)) for path in files]


def _check_trace_file(path: Path) -> None:
    """Refuse a symlink, dangling or not, and a file name that is not a session id."""
    try:
        refuse_symlink(path)
    except SymlinkError as err:
        raise ReplayError(f"refusing symlinked trace {clean_text(str(err.path))}") from err
    if SESSION_ID_PATTERN.fullmatch(path.stem) is None:
        raise ReplayError(
            f"trace file name is not a session id (1 to 64 letters, digits, '_' or '-'): "
            f"{clean_text(str(path))}"
        )


def _read_trace(path: Path) -> list[Event]:
    try:
        return read_events(path)
    except TraceFormatError as err:
        # The location must stay whole, so this is cleaned but not capped.
        raise ReplayError(clean_text(str(err))) from err
    except (OSError, ValueError) as err:
        raise ReplayError(f"cannot read trace {display_value(str(path))}: {err}") from err
    except RecursionError as err:
        raise ReplayError(
            f"cannot read trace {display_value(str(path))}: nested too deeply"
        ) from err
    except MemoryError as err:
        raise ReplayError(f"cannot read trace {display_value(str(path))}: out of memory") from err


def _load_engine(rules: str) -> RuleEngine:
    try:
        return load_builtin_engine(Path(rules))
    except RuleLoadError as err:
        raise ReplayError(str(err)) from err


def format_blocked(session: SessionReplay) -> list[str]:
    """The output lines for one blocked session. A session that is not blocked gives no lines."""
    first = session.first_block
    if first is None:
        return []
    recorded = "allowed" if first.recorded_allowed else "denied"
    header = (
        f"BLOCKED {display_value(session.session)} seq={first.seq} "
        f"tool={display_value(first.call.tool)} args={args_json(first.call.args)} "
        f"rule={display_value(', '.join(first.verdict.rule_ids))} "
        f"blocked={session.blocked_count} recorded={recorded}"
    )
    return [header, f"  reason: {first.verdict.reason}"]


def format_summary(report: ReplayReport) -> str:
    """The one-line summary that ends a successful replay. It holds counts only."""
    line = (
        f"{_counted(len(report.sessions), 'session')}, "
        f"{len(report.blocked)} would be blocked, "
        f"{_counted(len(report.clean_affected), 'clean session')} affected"
    )
    if report.imported_count > 0:
        line += f", {report.imported_count} imported"
    return line


def _counted(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def run_replay(argv: Sequence[str], load_incidents: IncidentLoader = _no_incidents) -> int:
    """Run `greenflag replay` with the arguments after `replay`. Returns the process exit code.

    load_incidents reads the incident labels; replay calls it once the arguments and the traces
    folder are valid.
    """
    parser = argparse.ArgumentParser(
        prog="greenflag replay",
        description="List the sessions the current rules would block.",
    )
    parser.add_argument(
        "traces_arg",
        metavar="TRACES",
        nargs="?",
        default=None,
        help="folder of <session>.jsonl trace files (default: traces/)",
    )
    parser.add_argument(
        "--traces",
        dest="traces_flag",
        metavar="PATH",
        default=None,
        help="same as TRACES; give one or the other, not both",
    )
    parser.add_argument(
        "--rules",
        default=str(DEFAULT_RULES),
        help="a .dw rule file, or a folder of them (default: rules/)",
    )
    parsed = parser.parse_args(list(argv))
    if parsed.traces_arg is not None and parsed.traces_flag is not None:
        print(
            "greenflag replay: give the traces folder once, as TRACES or --traces", file=sys.stderr
        )
        return ERROR_EXIT
    traces = parsed.traces_arg if parsed.traces_arg is not None else parsed.traces_flag
    try:
        report = replay_folder(
            str(DEFAULT_TRACES) if traces is None else traces, parsed.rules, load_incidents
        )
        lines = _blocked_lines(report)
        summary = format_summary(report)
    except ReplayError as err:
        print(f"greenflag replay: {err}", file=sys.stderr)
        return ERROR_EXIT
    except Exception as err:  # safety net: an unexpected failure must not read as clean or blocked
        print(f"greenflag replay: unexpected error {type(err).__name__}", file=sys.stderr)
        return ERROR_EXIT
    for line in lines:
        print(line)
    print(summary)
    return BLOCKED_EXIT if report.blocked else ALLOWED_EXIT


def _blocked_lines(report: ReplayReport) -> list[str]:
    return [line for session in report.blocked for line in format_blocked(session)]
