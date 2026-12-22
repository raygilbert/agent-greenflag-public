"""Core value objects: a tool call, the gate's verdict on it, and one trace event."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType

TERMINAL = frozenset({"succeeded", "failed", "cancelled", "timed_out", "unknown"})


def terminal_status(value: object) -> str:
    if not isinstance(value, str) or value not in TERMINAL:
        raise ValueError("invalid tool completion status")
    return value


@dataclass(frozen=True, slots=True)
class Call:
    """A tool call the agent wants to make: the tool name and its arguments.

    Only the top level of args is frozen: the call keeps a private copy behind a read-only
    view, so the caller's dict cannot change it. Nested dicts and lists stay mutable, so do
    not mutate them after the call is made.
    """

    tool: str
    args: Mapping[str, object]

    def __post_init__(self) -> None:
        object.__setattr__(self, "args", MappingProxyType(dict(self.args)))

    def __hash__(self) -> int:
        # Argument values may be unhashable, so hash only the keys. Equal calls have equal keys,
        # so equal calls still hash equal.
        return hash((self.tool, frozenset(self.args)))


IMPORTED_REASON = "imported from a transcript: already executed, not decided by the gate"
"""The reason the importer gives every imported event. Replay matches it exactly to find imports."""


@dataclass(frozen=True, slots=True)
class Verdict:
    """The gate's decision on one call, with the rules that decided it."""

    allowed: bool
    rule_ids: tuple[str, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class Event:
    """One recorded step in a session: the call, what came back, and the verdict.

    result_at says when the result arrived, as a count of the session's decisions: the result
    was recorded after `result_at` decisions had been made, so the decision at position p (from
    0) could see it only when result_at <= p. None means the arrival is not known, as in a trace
    that stores the result on the decision line: the result then counts for every later decision.
    result_ts is when the result was recorded, or "" when that is not known.
    """

    session: str
    seq: int
    ts: str
    call: Call
    result: object
    verdict: Verdict
    result_at: int | None = None
    result_ts: str = ""
    invocation_id: str | None = None
    outcome: str = "unknown"
    identity: str = ""
    validation: str = "unchecked"
    input_error: str = ""

    @property
    def completed(self) -> bool:
        return (
            self.result_at is not None
            or self.result is not None
            or self.outcome in ("succeeded", "failed", "cancelled", "timed_out")
        )

    def __hash__(self) -> int:
        # result may hold unhashable values (dicts, lists), so it is left out of the hash.
        return hash((self.session, self.seq, self.ts, self.call, self.verdict))


def history_at(events: Sequence[Event], position: int) -> list[Event]:
    """The events before position, as the decision at position saw them.

    A result that arrived later (result_at > position) is hidden: its event shows result None,
    as a pending call does. Replay, diff, learn and the live gate all decide from this view, so
    a delayed result is never credited to a decision made before it arrived.
    """
    return [
        event
        if event.result_at is None or event.result_at <= position
        else replace(
            event,
            result=None,
            result_at=None,
            result_ts="",
            outcome="pending",
            validation="unchecked",
        )
        for event in events[:position]
    ]
