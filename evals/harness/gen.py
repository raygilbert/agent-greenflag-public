"""Type-directed generators: well-typed calls and long sessions for a use case's tools.

Values come from pools built from the use case itself: the literals and bounds its rules and
invariants mention (and one step either side of each number), strings that match each pattern,
the small-world values, and a few plain fillers. Building only well-typed values is what made
Cedar's generators find the most bugs; the pools push values to the edges the rules care about.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from agent_greenflag.model import Call, Event
from agent_greenflag.prove.tool_model import FieldType, ToolSpec
from agent_greenflag.rules import (
    CallRef,
    CallTest,
    Condition,
    Count,
    FieldTest,
    Op,
    Rule,
    Seen,
    Sum,
)
from evals.harness.data import ALLOWED, DENIED, UseCase
from evals.harness.prng import Rng

_FILL = ("", "x", "a/b", "-", "1")


def _tests(condition: Condition) -> Iterable[tuple[Op, object]]:
    if isinstance(condition, Seen | Count | Sum):
        for test in condition.tests:
            yield test.op, test.value
    if isinstance(condition, Count | Sum):
        yield condition.op, condition.bound
    if isinstance(condition, CallTest):
        yield condition.op, condition.value


def _literals(conditions: Iterable[Condition]) -> tuple[list[str], list[str], list[float]]:
    strings: list[str] = []
    patterns: list[str] = []
    numbers: list[float] = []
    for condition in conditions:
        for op, value in _tests(condition):
            if isinstance(value, CallRef | bool):
                continue
            if isinstance(value, str):
                (patterns if op in (Op.MATCHES, Op.NOT_MATCHES) else strings).append(value)
            elif isinstance(value, int | float):
                numbers.append(value)
    return strings, patterns, numbers


def _instances(pattern: str, rng: Rng, count: int) -> list[str]:
    out = []
    for _ in range(count):
        text = "".join(
            rng.pick(_FILL) if ch == "*" else (rng.pick("abc.") if ch == "?" else ch)
            for ch in pattern
        )
        out.append(text)
    return out


@dataclass
class Pools:
    """Candidate values per `tool.arg` and `tool.result.field`, plus shared fallbacks."""

    strings: list[str] = field(default_factory=list)
    integers: list[int] = field(default_factory=list)
    numbers: list[float] = field(default_factory=list)
    by_field: dict[str, list[object]] = field(default_factory=dict)


def pools(uc: UseCase, rules: Sequence[Rule], rng: Rng) -> Pools:
    conditions: list[Condition] = [c for r in rules for c in r.conditions]
    conditions += [c for p in uc.invariants for c in p.conditions]
    strings, patterns, numbers = _literals(conditions)
    found = Pools()
    found.strings = sorted(set(strings)) + ["s1", "s2", "s3"]
    for pattern in sorted(set(patterns)):
        found.strings += _instances(pattern, rng, 6)
    ints: set[int] = {0, 1, 2, -1}
    for number in numbers:
        base = int(number)
        ints |= {base - 1, base, base + 1, base // 2, base // 3 + 1}
    found.integers = sorted(ints)
    found.numbers = sorted({float(i) for i in ints} | {n + 0.5 for n in ints})
    for key, values in uc.world_values.items():
        found.by_field[key] = list(values)
        found.strings += [v for v in values if isinstance(v, str)]
    return found


def _value(kind: FieldType, key: str, p: Pools, rng: Rng) -> object:
    local = [v for v in p.by_field.get(key, []) if _fits(kind, v)]
    if local and rng.chance(60):
        return rng.pick(local)
    if kind is FieldType.STRING:
        return rng.pick(p.strings)
    if kind is FieldType.INTEGER:
        return rng.pick(p.integers) if rng.chance(80) else rng.between(-1000, 100_000)
    if kind is FieldType.NUMBER:
        return rng.pick(p.numbers)
    return rng.chance(50)


def _fits(kind: FieldType, value: object) -> bool:
    match kind:
        case FieldType.STRING:
            return type(value) is str
        case FieldType.INTEGER:
            return type(value) is int
        case FieldType.NUMBER:
            return type(value) in (int, float)
        case FieldType.BOOLEAN:
            return type(value) is bool


def call_for(spec: ToolSpec, p: Pools, rng: Rng) -> Call:
    args = {name: _value(kind, f"{spec.name}.{name}", p, rng) for name, kind in spec.args.items()}
    return Call(tool=spec.name, args=args)


def result_for(spec: ToolSpec, call: Call, p: Pools, rng: Rng) -> object:
    """A result that meets the tool's `ensures` facts of the form `result.f == value`."""
    if not spec.result:
        return None
    result: dict[str, object] = {
        name: _value(kind, f"{spec.name}.result.{name}", p, rng)
        for name, kind in spec.result.items()
    }
    for fact in spec.ensures:
        _apply(fact, result, call)
    return result


def _apply(fact: FieldTest, result: dict[str, object], call: Call) -> None:
    if fact.op is not Op.EQ:
        return
    value = call.args.get(fact.value.name) if isinstance(fact.value, CallRef) else fact.value
    result[fact.field.name] = value


def pick_tool(uc: UseCase, rng: Rng, favour: Sequence[str] = ()) -> ToolSpec:
    if favour and rng.chance(50):
        spec = uc.tools.lookup(rng.pick(favour))
        if spec is not None:
            return spec
    return rng.pick(uc.tools.tools)


Decider = Callable[[Sequence[Event], Call], bool]


def session(
    uc: UseCase,
    decide: Decider,
    rng: Rng,
    length: int,
    p: Pools,
    name: str = "gen",
    flip_percent: int = 10,
) -> list[Event]:
    """A session of `length` calls. `decide(history, call) -> bool` gives the recorded verdict;
    about flip_percent of the recorded verdicts are flipped, so look-back meets denied calls that
    a live gate would have allowed and the reverse (replay must not trust recorded verdicts)."""
    events: list[Event] = []
    for seq in range(length):
        spec = pick_tool(uc, rng)
        call = call_for(spec, p, rng)
        allowed = decide(events, call)
        if rng.chance(flip_percent):
            allowed = not allowed
        result = result_for(spec, call, p, rng) if allowed else None
        events.append(Event(name, seq, "", call, result, ALLOWED if allowed else DENIED))
    return events


def tool_specs(uc: UseCase) -> Mapping[str, ToolSpec]:
    return {spec.name: spec for spec in uc.tools.tools}
