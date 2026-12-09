"""Core value objects: a tool call, the gate's verdict on it, and one trace event."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType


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
    """One recorded step in a session: the call, what came back, and the verdict."""

    session: str
    seq: int
    ts: str
    call: Call
    result: object
    verdict: Verdict

    def __hash__(self) -> int:
        # result may hold unhashable values (dicts, lists), so it is left out of the hash.
        return hash((self.session, self.seq, self.ts, self.call, self.verdict))
