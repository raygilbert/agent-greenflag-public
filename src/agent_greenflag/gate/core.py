"""Gate core: decide(history, call) asks the rule engine for a verdict and traces the decision.

Callers may pass plain dicts ({"tool", "args", "result", "verdict"}) or model objects (Event,
Call). Dicts are converted here, at the edge, so the engine only ever sees Event and Call.

Verdict strings in history: a missing or None verdict and "allow" mean allowed; "deny" means
denied; any other value is malformed.

Fail closed. decide() never raises and never returns an allow it could not audit:
- malformed input (call or history) is denied with a reason. The decision is traced when a valid
  Call exists to record. A bad history entry is not dropped, because dropping it would remove it
  from look-back and could let a call through.
- an engine error is denied with "denied: gate error: <ExceptionType>".
- a trace write error keeps a deny the engine computed; it turns an allow into a
  "denied: gate error" deny, because an allow that is not traced cannot be audited.

Time: the clock is read once per decision. That one reading is `now` for the engine's time
windows and the traced event's `ts`, so the trace shows exactly the time the rules saw. A clock
that raises gives the engine `now=None`, which fails a windowed rule closed, and an allow that
then cannot be stamped becomes a gate-error deny, as before.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from agent_greenflag.engine import RuleEngine
from agent_greenflag.engine.validation import ValidatedEngine
from agent_greenflag.model import Call, Event, Verdict, history_at
from agent_greenflag.traces import append_event

HistoryEntry = Event | Mapping[str, object]
CallInput = Call | Mapping[str, object]

DEFAULT_SESSION = "default"


class GateInputError(ValueError):
    """A history entry or call that is not a valid tool call record. Names the entry."""


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _malformed(err: GateInputError) -> Verdict:
    return Verdict(allowed=False, rule_ids=(), reason=f"denied: malformed input: {err}")


def _gate_error(err: Exception) -> Verdict:
    return Verdict(allowed=False, rule_ids=(), reason=f"denied: gate error: {type(err).__name__}")


class Gate:
    """Decides calls with one engine and appends each decision to an optional trace file."""

    def __init__(
        self,
        engine: RuleEngine,
        *,
        trace_path: Path | None = None,
        session: str = DEFAULT_SESSION,
        invocation_id: str | None = None,
        clock: Callable[[], str] = _utc_now,
    ) -> None:
        self._invocation_id = invocation_id
        self._engine = engine
        self._strict = engine if isinstance(engine, ValidatedEngine) else None
        self._trace_path = trace_path
        self._session = session
        self._clock = clock
        self._next_seq: dict[str, int] = {}

    def decide(
        self,
        history: Sequence[HistoryEntry],
        call: CallInput,
        *,
        session: str | None = None,
        seq: int | None = None,
    ) -> Verdict:
        """Return the verdict on call given the session's earlier history, oldest first.

        session defaults to the gate's session. seq defaults to the next traced position for
        that session, counted by this gate. An explicit seq overrides the counter for that
        event only; the counter never moves backwards.
        """
        session_id = self._session if session is None else session
        try:
            proposed = _to_call(call, "call")
        except GateInputError as err:
            # No valid Call exists to record, so this denial is not traced.
            return _malformed(err)
        try:
            earlier = [_to_event(entry, session_id, index) for index, entry in enumerate(history)]
        except GateInputError as err:
            return self._record(session_id, seq, proposed, _malformed(err))
        now = self._read_clock()
        try:
            seen = history_at(earlier, len(earlier))
            identity = self._strict.identity if self._strict else ""
            if any(event.identity != identity for event in seen):
                return Verdict(
                    False, (), "denied: policy or tool model changed, start a new session"
                )
            verdict = self._engine.evaluate(seen, proposed, now=now)
        except Exception as err:
            verdict = _gate_error(err)
        return self._record(session_id, seq, proposed, verdict, now)

    def _read_clock(self) -> str | None:
        try:
            return self._clock()
        except Exception:
            return None

    def _record(
        self,
        session_id: str,
        seq: int | None,
        call: Call,
        verdict: Verdict,
        now: str | None = None,
    ) -> Verdict:
        if self._trace_path is None:
            return verdict
        try:
            ts = self._clock() if now is None else now
            decided = Event(
                outcome="pending" if verdict.allowed else "unknown",
                invocation_id=self._invocation_id,
                identity=self._strict.identity if self._strict else "",
                input_error=(self._strict.input_error(call) or "") if self._strict else "",
                session=session_id,
                seq=self._next_seq.get(session_id, 0) if seq is None else seq,
                ts=ts,
                call=call,
                result=None,
                verdict=verdict,
            )
            append_event(self._trace_path, decided)
        except Exception as err:
            if not verdict.allowed:
                return verdict
            return _gate_error(err)
        self._next_seq[session_id] = max(self._next_seq.get(session_id, 0), decided.seq + 1)
        return verdict


def _to_event(entry: object, session: str, seq: int) -> Event:
    if isinstance(entry, Event):
        return entry
    where = f"history[{seq}]"
    record = _mapping(entry, where)
    # Dict history has no timestamp; ts stays empty for these events.
    return Event(
        session=session,
        seq=seq,
        ts="",
        call=_to_call(record, where),
        result=record.get("result"),
        verdict=_to_verdict(record.get("verdict"), where),
    )


def _to_call(raw: object, where: str) -> Call:
    if isinstance(raw, Call):
        return raw
    record = _mapping(raw, where)
    tool = record.get("tool")
    if not isinstance(tool, str) or not tool:
        raise GateInputError(f"{where}: 'tool' must be a non-empty string")
    args = record.get("args", {})
    if not isinstance(args, Mapping):
        raise GateInputError(f"{where}: 'args' must be a mapping")
    return Call(tool=tool, args=args)


def _to_verdict(raw: object, where: str) -> Verdict:
    if isinstance(raw, Verdict):
        return raw
    if raw is None or raw == "allow":
        return Verdict(allowed=True, rule_ids=(), reason="allowed: recorded in history")
    if raw == "deny":
        return Verdict(allowed=False, rule_ids=(), reason="denied: recorded in history")
    raise GateInputError(f"{where}: 'verdict' must be 'allow' or 'deny', got {raw!r}")


def _mapping(raw: object, where: str) -> Mapping[str, object]:
    if not isinstance(raw, Mapping):
        raise GateInputError(f"{where}: expected a mapping, got {type(raw).__name__}")
    return raw
