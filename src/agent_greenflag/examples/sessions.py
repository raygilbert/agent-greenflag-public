"""Shared helpers for the example generators: steps, deterministic values, and session events.

Nothing here reads the wall clock or a random source. Timestamps count from a fixed start, and
values come from SeededValues, so the same seed gives the same bytes on every run.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from agent_greenflag.model import Call, Event, Verdict

SESSION_START = datetime(2026, 1, 5, 9, 0, 0, tzinfo=UTC)
SESSION_SPACING = timedelta(minutes=5)
RECORDED_REASON = "allowed"

_MULTIPLIER = 1103515245
_INCREMENT = 12345
_MODULUS = 2**31


@dataclass(frozen=True)
class Denial:
    """The verdict a live gate with the shipped rules gives a violating call."""

    rule_id: str
    reason: str


@dataclass(frozen=True)
class Step:
    """One call in a synthetic session: tool, arguments, result, and the denial, if blocked."""

    tool: str
    args: Mapping[str, object]
    result: object
    denial: Denial | None = None


def denied(step: Step, rule_id: str, reason: str) -> Step:
    """Mark a step as the violating call. The gate denied it, so it never ran and has no result."""
    return replace(step, result=None, denial=Denial(rule_id=rule_id, reason=reason))


class SeededValues:
    """A linear congruential generator. The same seed always gives the same sequence."""

    def __init__(self, seed: int) -> None:
        self._state = seed % _MODULUS

    def below(self, bound: int) -> int:
        """Return the next value in range(bound)."""
        self._state = (self._state * _MULTIPLIER + _INCREMENT) % _MODULUS
        return self._state % bound

    def between(self, low: int, high: int) -> int:
        """Return the next value in the inclusive range low to high."""
        return low + self.below(high - low + 1)


def build_session(prefix: str, index: int, steps: Sequence[Step]) -> list[Event]:
    """Turn steps into the events of session number index (0-based), in call order.

    Steps with no denial were allowed when they ran. A step with a denial is recorded as the
    live gate would have recorded it: allowed=false, its rule id and reason, no result. Replay
    decides every event again, so the recorded verdicts feed no replay decision.
    """
    session_id = f"{prefix}-{index + 1:02d}"
    start = SESSION_START + SESSION_SPACING * index
    return [
        Event(
            session=session_id,
            seq=seq,
            ts=(start + timedelta(seconds=seq)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            call=Call(tool=step.tool, args=dict(step.args)),
            result=step.result,
            verdict=_recorded_verdict(step),
        )
        for seq, step in enumerate(steps)
    ]


def _recorded_verdict(step: Step) -> Verdict:
    if step.denial is None:
        return Verdict(allowed=True, rule_ids=(), reason=RECORDED_REASON)
    return Verdict(allowed=False, rule_ids=(step.denial.rule_id,), reason=step.denial.reason)
