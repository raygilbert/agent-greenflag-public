"""The gate as a Python library: load rules, then decide each tool call before it runs.

Two ways to keep a session's history:

- Gate: the caller keeps the history and passes it to every decide(history, call). This suits an
  application that already stores its agent's calls, for example in its own database.
- SessionGate: the gate keeps each session's history in `<traces>/<session>.jsonl`, the same files
  the Claude Code hook and the MCP proxy write, so replay, check, learn and mark read them as they
  are. Call record_result after the tool runs, so rules that look back at a result can see it.

Both fail closed: decide never raises, and any error it cannot audit becomes a deny.

The names in agent_greenflag.gate.__all__ are the stable interface; everything else may change.
SessionGate is POSIX only, like the hook and the proxy (it locks each session with fcntl).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from agent_greenflag.engine import RuleEngine
from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.gate.core import CallInput, Gate, _gate_error, _to_call, _utc_now
from agent_greenflag.gate.session import (
    SessionError,
    awaiting_result,
    check_session_id,
    ensure_folder,
    read_history,
    record_result,
    session_lock,
    trace_path,
)
from agent_greenflag.model import Call, Verdict
from agent_greenflag.rules import parse_rules
from agent_greenflag.traces import TraceReader
from agent_greenflag.workspace import RuleLoadError, load_builtin_engine

PathLike = str | os.PathLike[str]


class ResultNotRecordedError(Exception):
    """record_result could not attach a result to the session's trace. The message says why."""


def load_rules(path: PathLike, *more: PathLike) -> RuleEngine:
    """Load the rules in a `.dw` file, or in every `.dw` file of a folder, and in each of `more`.

    Pass several paths to layer rule packs, such as a project's rules and one tenant's rules on
    top. Every rule from every path applies. Raises RuleLoadError when a file cannot be read or
    parsed, a path defines no rule, or two rules share an id (ignoring case), even across paths.
    """
    return load_builtin_engine(Path(path), *(Path(extra) for extra in more))


def rules_from_text(text: str, *, source: str = "<rules>") -> RuleEngine:
    """Parse rules written in the `.dw` language. `source` names them in error messages.

    Raises RuleLoadError when the text does not parse or defines no rule.
    """
    try:
        rules = parse_rules(text, source=source)
    except ValueError as err:
        raise RuleLoadError(f"cannot load rules: {err}") from err
    if not rules:
        raise RuleLoadError("cannot load rules: no rules defined")
    return BuiltinEngine(rules)


class SessionGate:
    """Decides calls and keeps each session's history in a folder of trace files."""

    def __init__(
        self,
        rules: RuleEngine,
        traces: PathLike,
        *,
        clock: Callable[[], str] = _utc_now,
    ) -> None:
        self._engine = rules
        self._traces = Path(traces)
        self._clock = clock
        self._readers: dict[str, TraceReader] = {}

    def decide(self, session: str, call: CallInput) -> Verdict:
        """Return the verdict on call, given every earlier call recorded for session.

        The decision is appended to the session's trace. session is 1 to 64 letters, digits,
        '_' or '-'. call is a Call or a mapping {"tool": ..., "args": {...}}. Never raises: a bad
        session id, an unreadable or unwritable trace, or any other error denies the call.
        """
        return self._decide(session, call, None)

    def decide_with_id(self, session: str, call: CallInput) -> tuple[Verdict, str | None]:
        """Return (verdict, handle). Denied calls have no handle.

        verdict, handle = gate.decide_with_id(session, call)
        if verdict.allowed:
            gate.record_result(session, call, output, invocation_id=handle)

        Match the handle, session and call exactly, including after restart. Legacy calls
        without handles still pair newest-first among untagged decisions. Schema 1 and
        earlier schema 2 records without invocation_id remain untagged. The hook pairs
        tool_use_id values. MCP retains its request-to-decision sequence mapping.
        """
        handle = uuid4().hex
        verdict = self._decide(session, call, handle)
        return verdict, handle if verdict.allowed else None

    def _decide(self, session: str, call: CallInput, handle: str | None) -> Verdict:
        try:
            session_id = check_session_id(session)
            ensure_folder(self._traces)
            path = trace_path(self._traces, session_id)
            with session_lock(self._traces, session_id):
                history = read_history(path, self._reader(session_id, path))
                gate = Gate(
                    self._engine,
                    trace_path=path,
                    session=session_id,
                    clock=self._clock,
                    invocation_id=handle,
                )
                return gate.decide(history, call, seq=len(history))
        except SessionError as err:
            return Verdict(allowed=False, rule_ids=(), reason=f"denied: {err}")
        except Exception as err:
            return _gate_error(err)

    def _reader(self, session: str, path: Path) -> TraceReader:
        reader = self._readers.get(session)
        if reader is None:
            reader = self._readers[session] = TraceReader(path)
        return reader

    def record_result(
        self,
        session: str,
        call: CallInput,
        result: object,
        *,
        invocation_id: str | None = None,
        outcome: str = "succeeded",
    ) -> None:
        """Record what a tool returned for the newest allowed, unanswered decision for this call.

        Use outcome="failed", "cancelled", "timed_out" or "unknown" for other terminal
        outcomes. A normal return, including None, means succeeded. A prerequisite such as
        'where outcome.status == "succeeded" and result.approved == true' requires both
        execution success and business approval. outcome.completed tests arrival alone.
        Untagged historical results have unknown status. Missing callbacks remain pending.

        The result is appended as its own trace line, so later decisions see it and earlier ones
        do not, in replay as they did live. result must be JSON serializable. Raises
        ResultNotRecordedError when the session has no such decision or the trace cannot be read
        or written.
        """
        try:
            session_id = check_session_id(session)
            proposed: Call = _to_call(call, "call")
            path = trace_path(self._traces, session_id)
            with session_lock(self._traces, session_id):
                history = read_history(path, self._reader(session_id, path))
                index = awaiting_result(history, proposed, invocation_id)
                record_result(
                    path,
                    history[index],
                    result,
                    self._clock(),
                    outcome=outcome,
                    engine=self._engine,
                )
        except (SessionError, ValueError) as err:
            raise ResultNotRecordedError(str(err)) from err
