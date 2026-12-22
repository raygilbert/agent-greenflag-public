"""Optional gate contract. Ordinary rule engines do not load a model or a solver."""

from collections.abc import Callable
from pathlib import Path
from typing import Protocol, runtime_checkable

from agent_greenflag.engine import RuleEngine
from agent_greenflag.model import Call


@runtime_checkable
class ValidatedEngine(RuleEngine, Protocol):
    @property
    def identity(self) -> str: ...
    def input_error(self, call: Call) -> str | None: ...
    def result_error(self, call: Call, result: object) -> str | None: ...


StrictLoader = Callable[[Path, Path], ValidatedEngine]
