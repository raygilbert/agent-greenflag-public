"""Gate-internal helpers shared by the adapters: the Claude Code hook and the MCP proxy.

Session identity, the per-session trace store (an exclusive fcntl lock per session, read, and
rewrite), and rule loading live here, so every adapter applies the same checks in the same order.
Each failure is a SessionError whose message is the reason shown to the agent, without a prefix.

Only the gate adapters import this module: agent_greenflag.gate.hook, agent_greenflag.gate.mcp_proxy
and agent_greenflag.gate.library. POSIX only (fcntl).
"""

from __future__ import annotations

import fcntl
import os
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from agent_greenflag import workspace
from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.model import Call, Event
from agent_greenflag.traces import read_events, write_events
from agent_greenflag.workspace import SESSION_ID_PATTERN, RuleLoadError, load_builtin_engine


class SessionError(Exception):
    """A session, rule, or trace problem that stops a decision. The message is the reason."""


def check_session_id(value: object) -> str:
    """Return value if it is a safe session id, else raise SessionError. Blocks path traversal."""
    if not isinstance(value, str) or SESSION_ID_PATTERN.fullmatch(value) is None:
        raise SessionError("session_id must be 1 to 64 letters, digits, '_' or '-'")
    return value


def load_engine(rules: Path) -> BuiltinEngine:
    """Load the rules for a gate adapter. A load failure becomes the reason shown to the agent."""
    try:
        return load_builtin_engine(rules)
    except RuleLoadError as err:
        raise SessionError(str(err)) from err


def ensure_folder(traces: Path) -> None:
    """Create the trace folder if it is missing."""
    try:
        traces.mkdir(parents=True, exist_ok=True)
    except OSError as err:
        raise SessionError(f"cannot create trace folder: {err}") from err


def trace_path(traces: Path, session: str) -> Path:
    """The trace file for a session. The session must already pass check_session_id."""
    return traces / f"{session}.jsonl"


@contextmanager
def session_lock(traces: Path, session: str) -> Iterator[None]:
    """Hold the exclusive lock for one session across a read, decide, or rewrite."""
    lock_path = traces / f"{session}.lock"
    refuse_symlink(lock_path)
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as err:
        raise SessionError(f"cannot open session lock: {err}") from err
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError as err:
        os.close(fd)
        raise SessionError(f"cannot lock session: {err}") from err
    try:
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the flock


def refuse_symlink(path: Path) -> None:
    """Refuse to read or write through a symbolic link. The check is shared with replay."""
    try:
        workspace.refuse_symlink(path)
    except workspace.SymlinkError as err:
        raise SessionError(f"refusing symlinked file {err.path.name}") from err


def read_history(path: Path) -> list[Event]:
    """Read a session's trace, or return an empty history when the file does not exist yet."""
    refuse_symlink(path)
    if not path.exists():
        return []
    try:
        return read_events(path)
    except (OSError, ValueError) as err:
        raise SessionError(f"cannot read trace: {err}") from err


def rewrite_trace(path: Path, events: Sequence[Event]) -> None:
    """Replace a trace with events. Writes a sibling temp file, then renames it over the trace."""
    # The temp file is removed when anything fails, so a failed write never truncates the trace.
    refuse_symlink(path)
    try:
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    except OSError as err:
        raise SessionError(f"cannot create trace staging file: {err}") from err
    staging = Path(name)
    try:
        os.close(fd)
        write_events(staging, events)
        staging.replace(path)
    except (OSError, ValueError) as err:
        staging.unlink(missing_ok=True)
        raise SessionError(f"cannot write trace: {err}") from err


def awaiting_result(history: Sequence[Event], call: Call) -> int:
    """The index of the newest allowed event for this exact call that has no result yet."""
    for index in range(len(history) - 1, -1, -1):
        event = history[index]
        if event.result is None and event.verdict.allowed and _same_call(event.call, call):
            return index
    raise SessionError(f"no allowed trace event awaits a result for tool {call.tool!r}")


def _same_call(recorded: Call, call: Call) -> bool:
    return recorded.tool == call.tool and dict(recorded.args) == dict(call.args)
