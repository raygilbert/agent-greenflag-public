"""Counterexample witnesses: confirm one with the built-in engine, save it as a trace, drop stale.

The prover (solver.py) proposes a call sequence; `confirm` replays it through BuiltinEngine so a
prover bug can never be reported as a finding. Each call is decided at its own event time, so
a counterexample to a windowed rule is confirmed at the times the solver chose. Saved traces
are plain session files, so `greenflag replay` can re-decide them after the rules are fixed.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.model import Event, Verdict
from agent_greenflag.prove.properties import Property
from agent_greenflag.rules import Effect, Rule
from agent_greenflag.traces import write_events
from agent_greenflag.workspace import SESSION_ID_PATTERN, refuse_symlink

COUNTEREXAMPLE_REASON = "counterexample from greenflag check"
_ALLOWED = Verdict(allowed=True, rule_ids=(), reason=COUNTEREXAMPLE_REASON)
_EXECUTED = Verdict(allowed=True, rule_ids=(), reason="executed")


def confirm(rules: Sequence[Rule], prop: Property, events: Sequence[Event]) -> bool:
    """True when the engine allows every call, the last included, and the property fires on it.

    Fails closed: empty events or any unexpected error gives False.
    """
    if not events:
        return False
    try:
        engine = BuiltinEngine(rules)
        watcher = BuiltinEngine(
            [Rule(prop.id, Effect.FORBID, prop.tool, prop.conditions, prop.line)]
        )
        history: list[Event] = []
        for event in events:
            if not engine.evaluate(history, event.call, now=event.ts).allowed:
                return False
            history.append(replace(event, verdict=_EXECUTED))
        history.pop()
        return not watcher.evaluate(history, events[-1].call, now=events[-1].ts).allowed
    except Exception:  # fail closed on odd input
        return False


def write_counterexample(folder: Path, prop_id: str, events: Sequence[Event]) -> Path:
    """Write `<folder>/<prop_id>.jsonl` atomically and return its path.

    Raises ValueError for a bad id, SymlinkError for a linked folder or target (only those two
    paths are checked, not their parents), and NotADirectoryError when folder is a file. OSError
    from the write or the replace propagates. No temp file survives a failure. The file gets mode
    0o600 (from mkstemp), stricter than other trace files, which follow the umask.
    """
    if SESSION_ID_PATTERN.fullmatch(prop_id) is None:
        raise ValueError(f"bad property id {prop_id!r}")
    refuse_symlink(folder)
    if folder.exists() and not folder.is_dir():
        raise NotADirectoryError(f"{folder} is not a folder")
    target = folder / f"{prop_id}.jsonl"
    refuse_symlink(target)
    folder.mkdir(parents=True, exist_ok=True)
    session = f"check-{prop_id}"
    stamped = [replace(event, session=session, verdict=_ALLOWED) for event in events]
    fd, temp_name = tempfile.mkstemp(dir=folder, prefix=f".{prop_id}-", suffix=".tmp")
    os.close(fd)
    temp = Path(temp_name)
    try:
        write_events(temp, stamped)
        os.replace(temp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            temp.unlink()
        raise
    return target


def remove_stale(folder: Path, prop_id: str) -> bool:
    """Delete `<folder>/<prop_id>.jsonl` if present. Returns whether it existed.

    Raises ValueError for a bad id, SymlinkError for a linked folder or target (parents are not
    checked), and IsADirectoryError when the target is a directory.
    """
    if SESSION_ID_PATTERN.fullmatch(prop_id) is None:
        raise ValueError(f"bad property id {prop_id!r}")
    refuse_symlink(folder)
    target = folder / f"{prop_id}.jsonl"
    refuse_symlink(target)
    if target.is_dir():
        raise IsADirectoryError(f"{target} is a directory, not a counterexample file")
    try:
        target.unlink()
    except FileNotFoundError:
        return False
    return True
