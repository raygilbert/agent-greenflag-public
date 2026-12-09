"""A small seeded generator (SplitMix64), so every eval run is reproducible from its seed.

The standard library's random module would do, but a fixed algorithm written here cannot change
under a Python upgrade, which keeps the scorecard comparable across versions.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TypeVar

_T = TypeVar("_T")
_MASK = (1 << 64) - 1


class Rng:
    """SplitMix64. The same seed always gives the same sequence."""

    def __init__(self, seed: int) -> None:
        self._state = seed & _MASK

    def next64(self) -> int:
        self._state = (self._state + 0x9E3779B97F4A7C15) & _MASK
        z = self._state
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _MASK
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _MASK
        return z ^ (z >> 31)

    def below(self, bound: int) -> int:
        """A value in range(bound). bound must be positive."""
        if bound <= 0:
            raise ValueError(f"bound must be positive, got {bound}")
        return self.next64() % bound

    def between(self, low: int, high: int) -> int:
        """A value in the inclusive range low to high."""
        return low + self.below(high - low + 1)

    def chance(self, percent: int) -> bool:
        """True about percent times in a hundred."""
        return self.below(100) < percent

    def pick(self, items: Sequence[_T]) -> _T:
        return items[self.below(len(items))]

    def fork(self, salt: int) -> Rng:
        """An independent generator for one sub-task, so adding a sub-task never shifts another."""
        return Rng(self.next64() ^ (salt * 0xD1B54A32D192ED03))
