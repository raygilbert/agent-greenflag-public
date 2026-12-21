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

import dataclasses
import os
from collections.abc import Callable
from pathlib import Path

from agent_greenflag.engine import RuleEngine
from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.gate.core import CallInput, Gate, _gate_error, _to_call, _utc_now
from agent_greenflag.gate.session import (
    SessionError,
    awaiting_result,
    check_session_id,
    ensure_folder,
    read_history,
    rewrite_trace,
    session_lock,
    trace_path,
)
from agent_greenflag.model import Call, Verdict
from agent_greenflag.rules import parse_rules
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

    def decide(self, session: str, call: CallInput) -> Verdict:
        """Return the verdict on call, given every earlier call recorded for session.

        The decision is appended to the session's trace. session is 1 to 64 letters, digits,
        '_' or '-'. call is a Call or a mapping {"tool": ..., "args": {...}}. Never raises: a bad
        session id, an unreadable or unwritable trace, or any other error denies the call.
        """
        try:
            session_id = check_session_id(session)
            ensure_folder(self._traces)
            path = trace_path(self._traces, session_id)
            with session_lock(self._traces, session_id):
                history = read_history(path)
                gate = Gate(self._engine, trace_path=path, session=session_id, clock=self._clock)
                return gate.decide(history, call, seq=len(history))
        except SessionError as err:
            return Verdict(allowed=False, rule_ids=(), reason=f"denied: {err}")
        except Exception as err:
            return _gate_error(err)

    def record_result(self, session: str, call: CallInput, result: object) -> None:
        """Attach what a tool returned to the newest allowed, unanswered decision for this call.

        result must be JSON serializable. Raises ResultNotRecordedError when the session has no
        such decision or the trace cannot be read or rewritten.
        """
        try:
            session_id = check_session_id(session)
            proposed: Call = _to_call(call, "call")
            path = trace_path(self._traces, session_id)
            with session_lock(self._traces, session_id):
                history = read_history(path)
                index = awaiting_result(history, proposed)
                updated = list(history)
                updated[index] = dataclasses.replace(history[index], result=result)
                rewrite_trace(path, updated)
        except (SessionError, ValueError) as err:
            raise ResultNotRecordedError(str(err)) from err
