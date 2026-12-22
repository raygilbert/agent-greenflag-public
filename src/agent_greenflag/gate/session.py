"""Gate-internal helpers shared by the adapters: the Claude Code hook and the MCP proxy.

Session identity, the per-session trace store (an exclusive fcntl lock per session, read, and
append), and rule loading live here, so every adapter applies the same checks in the same order.
Each failure is a SessionError whose message is the reason shown to the agent, without a prefix.

Only the gate adapters import this module: agent_greenflag.gate.hook, agent_greenflag.gate.mcp_proxy
and agent_greenflag.gate.library. POSIX only (fcntl).
"""

from __future__ import annotations

import fcntl
import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from agent_greenflag import workspace
from agent_greenflag.engine import RuleEngine
from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.engine.validation import StrictLoader, ValidatedEngine
from agent_greenflag.model import Call, Event
from agent_greenflag.traces import TraceReader, append_result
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


def strict_engine(rules: Path, tools: Path, loader: StrictLoader | None) -> ValidatedEngine:
    if loader is None:
        raise SessionError("strict model loader is unavailable")
    try:
        return loader(rules, tools)
    except Exception as err:
        raise SessionError(f"invalid strict configuration: {err}") from err


def ensure_folder(traces: Path) -> None:
    """Create the trace folder if it is missing, readable by its owner only."""
    try:
        traces.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as err:
        raise SessionError(f"cannot create trace folder: {err}") from err


def trace_path(traces: Path, session: str) -> Path:
    """The trace file for a session. The session must already pass check_session_id."""
    return traces / f"{session}.jsonl"


@contextmanager
def session_lock(traces: Path, session: str) -> Iterator[None]:
    """Hold the exclusive lock for one session across a read, decide, or append."""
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


def read_history(path: Path, reader: TraceReader | None = None) -> list[Event]:
    """Read a session's trace, or return an empty history when the file does not exist yet.

    A long-lived adapter passes the same reader for a session on every call, so only the lines
    appended since its last call are parsed. The caller holds the session's lock.
    """
    refuse_symlink(path)
    if not path.exists():
        return []
    try:
        return (TraceReader(path) if reader is None else reader).read()
    except (OSError, ValueError) as err:
        raise SessionError(f"cannot read trace: {err}") from err


def record_result(
    path: Path,
    event: Event,
    result: object,
    ts: str,
    *,
    outcome: str = "succeeded",
    engine: RuleEngine | None = None,
) -> None:
    """Append the result line for one decision. The caller holds the session's lock.

    Earlier lines are never rewritten, so recording a result costs one appended line however long
    the session is, and the line's place shows which later decisions could see the result.
    """
    refuse_symlink(path)
    try:
        strict = engine if isinstance(engine, ValidatedEngine) else None
        if event.identity != (strict.identity if strict else ""):
            raise SessionError("strict configuration changed before completion")
        validation = "unchecked"
        problem = None
        if strict:
            if outcome == "succeeded":
                problem = strict.result_error(event.call, result)
            validation = "valid" if outcome == "succeeded" and not problem else "invalid"
            if validation == "invalid":
                result = None
        append_result(path, event, result, ts, outcome=outcome, validation=validation)
        if problem:
            raise SessionError(f"completion recorded but result rejected: {problem}")
    except (OSError, ValueError, TypeError) as err:
        raise SessionError(f"cannot write trace: {err}") from err


def awaiting_result(history: Sequence[Event], call: Call, invocation_id: str | None = None) -> int:
    """The index of the newest allowed event for this exact call that has no result yet."""
    for index in range(len(history) - 1, -1, -1):
        event = history[index]
        if event.invocation_id != invocation_id:
            continue
        # A result line can carry JSON null. Legacy inline results have no arrival marker.
        if event.completed:
            continue
        if event.verdict.allowed and _same_call(event.call, call):
            return index
    raise SessionError(f"no allowed trace event awaits a result for tool {call.tool!r}")


def _same_call(recorded: Call, call: Call) -> bool:
    return recorded.tool == call.tool and dict(recorded.args) == dict(call.args)
