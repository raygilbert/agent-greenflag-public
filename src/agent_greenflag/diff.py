"""Diff: show whether a rule change makes the rules more or less permissive, over recorded sessions.

`greenflag diff OLD NEW [--traces DIR]` loads two rule sets, each a .dw file or a folder of them,
and replays every session under the traces folder through both with
agent_greenflag.rulediff.compare.
Recorded verdicts are ignored. Only the calls are replayed.

Output, on stdout:
    <session> call <n> tool=<tool> args=<json> old=<allowed|denied> new=<allowed|denied>
    rule added: <id>  |  rule removed: <id>  |  rule changed: <id>
    <summary>

One line per session whose first differing call is listed, sorted by session id. The summary
always states the replayed counts: "MORE PERMISSIVE", "LESS PERMISSIVE" or "MIXED" over N sessions,
M calls, with the differing sessions and changed rules; "SAME OUTCOMES" over N sessions, M calls
when no call changed but a rule did; "no change" over N sessions, M calls when neither happened.
The summary holds counts only, never session ids or trace text.

Exit codes: 0 no change, 1 a call or a rule changed, 2 the diff cannot run. Exit 2 prints one line
to stderr that names the problem and the path, and nothing else.

Read only: nothing is written. Core-adjacent: imports no gate, cli, prove, learn, z3 or yaml
(tests/test_architecture.py). Values echoed from traces go through engine.builtin.display_value.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from agent_greenflag.engine.builtin import args_json, clean_text, display_value
from agent_greenflag.model import Event
from agent_greenflag.replay import ReplayError, read_sessions
from agent_greenflag.rulediff import DiffReport, Direction, RuleChanges, SessionDiff, compare
from agent_greenflag.rules import Rule
from agent_greenflag.workspace import (
    DEFAULT_TRACES,
    RuleLoadError,
    SymlinkError,
    load_rule_files,
    refuse_symlink,
)

NO_CHANGE_EXIT = 0
CHANGED_EXIT = 1
ERROR_EXIT = 2
PROG = "greenflag diff"
NO_CHANGE_SUMMARY = "no change"
DIRECTION_LABELS = {
    Direction.MORE_PERMISSIVE: "MORE PERMISSIVE",
    Direction.LESS_PERMISSIVE: "LESS PERMISSIVE",
    Direction.MIXED: "MIXED",
    Direction.NONE: "SAME OUTCOMES",
}


class DiffError(Exception):
    """The diff cannot run. The message is one line that names the problem and the path."""


class _DiffArgumentParser(argparse.ArgumentParser):
    """Reports a usage error as one line, not argparse's multi-line usage block."""

    def error(self, message: str) -> NoReturn:
        print(f"{PROG}: {clean_text(message)}", file=sys.stderr)
        raise SystemExit(ERROR_EXIT)


def _load_rules(side: str) -> list[Rule]:
    """Every rule in a .dw file or a folder of them. Symlinks, bad rules and duplicate ids fail."""
    path = Path(side)
    try:
        refuse_symlink(path)
    except SymlinkError as err:
        raise DiffError(f"refusing symlinked rules {clean_text(str(err.path))}") from err
    try:
        by_file = load_rule_files(path)
    except RuleLoadError as err:
        raise DiffError(clean_text(str(err))) from err
    return [rule for _, file_rules in by_file for rule in file_rules]


def _read_sessions(traces: str) -> dict[str, list[Event]]:
    try:
        return dict(read_sessions(traces))
    except ReplayError as err:
        raise DiffError(str(err)) from err


def diff_folders(old: str, new: str, traces: str) -> DiffReport:
    """Read the sessions, load both rule sets, and compare them. Raises DiffError."""
    sessions = _read_sessions(traces)
    old_rules = _load_rules(old)
    new_rules = _load_rules(new)
    try:
        return compare(old_rules, new_rules, sessions)
    except Exception as err:  # an engine failure must not read as no change
        raise DiffError(f"cannot diff: engine error {type(err).__name__}") from err


def _changed_rule_count(changes: RuleChanges) -> int:
    return len(changes.added) + len(changes.removed) + len(changes.changed)


def _unchanged(report: DiffReport) -> bool:
    return report.direction is Direction.NONE and _changed_rule_count(report.rules) == 0


def exit_code(report: DiffReport) -> int:
    """CHANGED_EXIT when a call or a rule changed, otherwise NO_CHANGE_EXIT."""
    return NO_CHANGE_EXIT if _unchanged(report) else CHANGED_EXIT


def format_report(report: DiffReport) -> list[str]:
    """The stdout lines for a diff: one per differing session, one per rule change, the summary."""
    changes = report.rules
    lines = [_session_line(diff) for diff in report.sessions]
    lines += [f"rule added: {clean_text(rule_id)}" for rule_id in changes.added]
    lines += [f"rule removed: {clean_text(rule_id)}" for rule_id in changes.removed]
    lines += [f"rule changed: {clean_text(rule_id)}" for rule_id in changes.changed]
    lines.append(_summary(report))
    return lines


def _session_line(diff: SessionDiff) -> str:
    return (
        f"{display_value(diff.session)} call {diff.position} "
        f"tool={display_value(diff.call.tool)} args={args_json(diff.call.args)} "
        f"old={_outcome(diff.old.allowed)} new={_outcome(diff.new.allowed)}"
    )


def _outcome(allowed: bool) -> str:
    return "allowed" if allowed else "denied"


def _replayed(report: DiffReport) -> str:
    sessions = _count(report.sessions_replayed, "session")
    calls = _count(report.calls_replayed, "call")
    return f"over {sessions}, {calls}"


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _summary(report: DiffReport) -> str:
    replayed = _replayed(report)
    rules = f"{_changed_rule_count(report.rules)} rule(s) changed"
    if _unchanged(report):
        return f"{NO_CHANGE_SUMMARY} {replayed}"
    if report.direction is Direction.NONE:
        return (
            f"{DIRECTION_LABELS[report.direction]} {replayed} (no recorded call differs): {rules}"
        )
    label = DIRECTION_LABELS[report.direction]
    return f"{label} {replayed}: {len(report.sessions)} session(s) differ, {rules}"


def run_diff(argv: Sequence[str]) -> int:
    """Run `greenflag diff` with the arguments after `diff`. Returns the process exit code."""
    parser = _DiffArgumentParser(
        prog=PROG,
        description="Show whether a rule change makes the rules more or less permissive.",
    )
    parser.add_argument(
        "old",
        metavar="OLD",
        help="the current rules: a .dw rule file, or a folder of them",
    )
    parser.add_argument(
        "new",
        metavar="NEW",
        help="the changed rules: a .dw rule file, or a folder of them",
    )
    parser.add_argument(
        "--traces",
        metavar="DIR",
        default=str(DEFAULT_TRACES),
        help="folder of <session>.jsonl trace files (default: traces/)",
    )
    parsed = parser.parse_args(list(argv))
    try:
        report = diff_folders(parsed.old, parsed.new, parsed.traces)
        lines = format_report(report)
    except DiffError as err:
        print(f"{PROG}: {err}", file=sys.stderr)
        return ERROR_EXIT
    except Exception as err:  # safety net: an unexpected failure must not read as no change
        print(f"{PROG}: unexpected error {type(err).__name__}", file=sys.stderr)
        return ERROR_EXIT
    for line in lines:
        print(line)
    return exit_code(report)
