"""The rule engine seam: the gate asks an engine for a verdict on one call.

Core code depends on this Protocol only. Engines live in their own modules (`builtin`, and the
Dogwood adapter later), so the gate never names a concrete engine.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from agent_greenflag.model import Call, Event, Verdict


class RuleEngine(Protocol):
    """Decides one call given the session's earlier events. Must not raise on untrusted data."""

    def evaluate(self, history: Sequence[Event], call: Call, *, now: str | None = None) -> Verdict:
        """Return the verdict on call. history holds the session's earlier events, oldest first.

        `now` is when the call is being decided, as ISO 8601 text: the gate's clock, or the
        event's own time on replay. Time windows (`within`) measure back from it. None means
        the time is unknown, so a windowed condition cannot be decided and fails closed.
        """
        ...
