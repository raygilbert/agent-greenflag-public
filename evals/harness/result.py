"""What each eval reports, and the budgets of the three tiers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Status = Literal["pass", "fail", "pending"]
MAX_LISTED = 12


@dataclass
class EvalResult:
    """One eval's outcome. `failures` holds the first few concrete failures, readable as is."""

    id: str
    title: str
    claim: str
    bar: str
    status: Status = "pass"
    metrics: dict[str, float | int | str] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    open_findings: list[str] = field(default_factory=list)
    seconds: float = 0.0

    def fail(self, message: str) -> None:
        self.status = "fail"
        if len(self.failures) < MAX_LISTED:
            self.failures.append(message)


@dataclass(frozen=True)
class Budget:
    """How much each eval does in one tier."""

    tier: str
    packaging_calls: int  # E4
    translation_histories: int  # E6
    walks_per_invariant: int  # E7
    world_cap: int  # E9: most sequences enumerated per world
    mutant_sessions: int  # E10
    learner_seeds: tuple[int, ...]  # E14, E15
    overhead_calls: int  # E5
    scaling: bool  # E13


FAST = Budget("fast", 10_000, 1_000, 200, 20_000, 40, (1, 2), 2_000, False)
DEEP = Budget(
    "deep", 1_000_000, 100_000, 20_000, 10_000_000, 300, tuple(range(1, 11)), 20_000, True
)
BUDGETS = {"fast": FAST, "deep": DEEP}
