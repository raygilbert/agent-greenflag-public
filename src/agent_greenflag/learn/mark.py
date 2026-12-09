"""`greenflag mark SESSION`: record that a person stepped in on a session.

Appends one row to interventions.jsonl in the current folder, the file `learn` and `replay` read.
The session must have a trace file in the traces folder, but the trace is never read: only its
name and that it is a regular file are checked. Exit 0 when the row is written or already there,
2 when mark cannot run. Nothing is written on exit 2 from a check made before the append.

`mark --list` prints the rows of that file, one per line, and touches neither the traces folder
nor the lock. It takes no SESSION, --kind, --note or --traces.

The session id, the kind and the note are untrusted, so everything echoed goes through clean_text
or display_value. Note limits and the file's format come from learn.interventions alone.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from agent_greenflag.engine.builtin import clean_text, display_value
from agent_greenflag.learn.interventions import (
    KINDS,
    MAX_NOTE_CHARS,
    Intervention,
    InterventionKind,
    InterventionsError,
    append_intervention,
    is_kind,
    list_interventions,
)
from agent_greenflag.workspace import (
    DEFAULT_TRACES,
    SESSION_ID_PATTERN,
    SymlinkError,
    refuse_symlink,
)

OK_EXIT = 0
ERROR_EXIT = 2
DEFAULT_KIND = "incident"
TRACE_SUFFIX = ".jsonl"
EMPTY_LIST_TEXT = "nothing is marked yet"
LIST_CONFLICT_TEXT = "--list takes no SESSION, --kind, --note or --traces"
SESSION_REQUIRED_TEXT = "SESSION is required unless --list is given"


class MarkError(Exception):
    """mark cannot run. The message is the one stderr line, without the command prefix."""


class _MarkArgumentParser(argparse.ArgumentParser):
    """Reports a usage error as one line, not argparse's multi-line usage block."""

    def error(self, message: str) -> NoReturn:
        print(f"greenflag mark: {clean_text(message)}", file=sys.stderr)
        raise SystemExit(ERROR_EXIT)


def run_mark(argv: Sequence[str]) -> int:
    """Run `greenflag mark` with the arguments after `mark`. Returns the process exit code."""
    parser = _parser()
    parsed = parser.parse_args(list(argv))
    _check_usage(parser, parsed)
    try:
        if parsed.list:
            return _list(Path.cwd())
        return _mark(parsed)
    except (MarkError, InterventionsError, OSError) as err:
        _fail(str(err))
    return ERROR_EXIT


def _check_usage(parser: argparse.ArgumentParser, parsed: argparse.Namespace) -> None:
    """Refuse a flag mix before any work: --list alone, or SESSION without --list."""
    if parsed.list:
        given = (parsed.session, parsed.kind, parsed.note, parsed.traces)
        if any(value is not None for value in given):
            parser.error(LIST_CONFLICT_TEXT)
    elif parsed.session is None:
        parser.error(SESSION_REQUIRED_TEXT)


def _parser() -> argparse.ArgumentParser:
    parser = _MarkArgumentParser(
        prog="greenflag mark",
        allow_abbrev=False,
        description="Record that a person stepped in on a session.",
    )
    parser.add_argument(
        "session", metavar="SESSION", nargs="?", default=None, help="the session id to mark"
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="print the marked sessions in interventions.jsonl and exit",
    )
    parser.add_argument(
        "--kind",
        choices=KINDS,
        default=None,
        help=f"what happened: {', '.join(KINDS)} (default: {DEFAULT_KIND})",
    )
    parser.add_argument("--note", default=None, help="a short note, up to 500 characters")
    parser.add_argument(
        "--traces",
        type=Path,
        default=None,
        help="folder of <session>.jsonl trace files (default: traces/); not with --list",
    )
    return parser


def _fail(message: str) -> None:
    print(f"greenflag mark: {clean_text(message)}", file=sys.stderr)


def _mark(parsed: argparse.Namespace) -> int:
    session: str = parsed.session
    kind = _kind_of(parsed.kind)
    note = _note_of(parsed.note)
    _check_session_trace(DEFAULT_TRACES if parsed.traces is None else parsed.traces, session)
    root = Path.cwd()
    intervention = Intervention(session=session, kind=kind, note=note)
    if append_intervention(root, intervention):
        print(f"marked {session} as {kind}")
    else:
        print(_already_marked_text(root, intervention))
    return OK_EXIT


def _kind_of(given: str | None) -> InterventionKind:
    """The kind to write: the one given, else the default. argparse already limits it to KINDS."""
    kind = DEFAULT_KIND if given is None else given
    if not is_kind(kind):
        raise MarkError(f"not a kind: {display_value(kind)}")
    return kind


def _note_of(given: str | None) -> str | None:
    """The note to write. An empty or whitespace-only note is no note. Over the limit is refused."""
    if given is None or not given.strip():
        return None
    if len(given) > MAX_NOTE_CHARS:
        raise MarkError(f"--note is over {MAX_NOTE_CHARS} characters (got {len(given)})")
    return given


def _already_marked_text(root: Path, intervention: Intervention) -> str:
    """The advisory line for a repeat mark. It says so when a new note was not stored.

    Read after the locked append, which never changes an existing row, so the stored note read
    here is the one that was kept. The write itself is decided by append_intervention alone.
    """
    text = f"{intervention.session} is already marked {intervention.kind}"
    try:
        stored = _stored_note(root, intervention)
    except (InterventionsError, OSError):
        return text
    if intervention.note is not None and intervention.note != stored:
        return f"{text} (note not changed)"
    return text


def _stored_note(root: Path, intervention: Intervention) -> str | None:
    for row in list_interventions(root):
        if (row.session, row.kind) == (intervention.session, intervention.kind):
            return row.note
    return None


def _list(root: Path) -> int:
    """Print one line per row of interventions.jsonl, in file order: session, kind, then note."""
    rows = list_interventions(root)
    if not rows:
        print(EMPTY_LIST_TEXT)
        return OK_EXIT
    for row in rows:
        fields = [clean_text(row.session), clean_text(row.kind)]
        note = clean_text(row.note or "")
        if note:
            fields.append(note)
        print("  ".join(fields))
    return OK_EXIT


def _check_session_trace(traces: Path, session: str) -> None:
    """Refuse an id that could name another file, a missing folder, and a missing or linked trace.

    The id is checked against the pattern before it becomes part of a path.
    """
    if SESSION_ID_PATTERN.fullmatch(session) is None:
        raise MarkError(
            f"not a session id (1 to 64 letters, digits, '_' or '-'): {display_value(session)}"
        )
    if not traces.is_dir():
        raise MarkError(f"traces folder not found: {display_value(str(traces))}")
    path = traces / f"{session}{TRACE_SUFFIX}"
    try:
        refuse_symlink(path)
    except SymlinkError as err:
        raise MarkError(f"refusing symlinked trace {display_value(str(err.path))}") from err
    if not path.is_file():
        raise MarkError(
            f"no trace for session {session}: looked for {display_value(str(path))} "
            "(use --traces DIR, or see mark --list)"
        )
