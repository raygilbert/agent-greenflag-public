"""STORY-035: the solver's time windows decide exactly like the engine's.

Differential: for every windowed condition kind, `evaluate_concrete` (the solver's encoding fed
constants) and `BuiltinEngine` agree on a grid of event times around the window's edge. Then the
search itself: a property the rules imply proves, one they do not imply yields a counterexample
that the engine confirms at the solver's own times.
"""

from __future__ import annotations

from itertools import product

import pytest

from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.prove.properties import Property
from agent_greenflag.prove.solver import (
    WINDOW_ANCHOR,
    Found,
    NotFound,
    Unknown,
    evaluate_concrete,
    find_violation,
)
from agent_greenflag.prove.tool_model import FieldType, ToolModel, ToolSpec
from agent_greenflag.prove.witness import confirm
from agent_greenflag.rules import parse_never, parse_rules
from agent_greenflag.timestamps import format_utc

TOOLS = ToolModel(
    tools=(
        ToolSpec("pay", {"who": FieldType.STRING, "cents": FieldType.INTEGER}, {}, ()),
        ToolSpec("read", {"who": FieldType.STRING}, {}, ()),
    )
)
NOW = WINDOW_ANCHOR + 10_000
RULES = {
    "seen": "forbid r on pay when seen read where arg.who == call.who within 1h",
    "unseen": "forbid r on pay when unseen read where arg.who == call.who within 1h",
    "count": "forbid r on pay when count pay where arg.who == call.who >= 2 within 1h",
    "sum": "forbid r on pay when sum pay.cents where arg.who == call.who + call.cents > 100 "
    "within 1h",
}
# Ages in seconds before NOW: well inside, on the edge, one past it, far outside.
AGES = (0, 1_800, 3_600, 3_601, 7_200)


def _event(seq: int, tool: str, age: int, cents: int = 60) -> Event:
    args: dict[str, object] = {"who": "ana"}
    if tool == "pay":
        args["cents"] = cents
    verdict = Verdict(allowed=True, rule_ids=(), reason="")
    return Event("s", seq, format_utc(NOW - age), Call(tool, args), None, verdict)


def _histories() -> list[tuple[Event, ...]]:
    found: list[tuple[Event, ...]] = [()]
    for tool in ("read", "pay"):
        for ages in product(AGES, repeat=2):
            ordered = sorted(ages, reverse=True)
            found.append(tuple(_event(i, tool, age) for i, age in enumerate(ordered)))
    return found


CASES = [
    pytest.param(kind, history, id=f"{kind}-{n}")
    for kind in RULES
    for n, history in enumerate(_histories())
]


@pytest.mark.parametrize(("kind", "history"), CASES)
def test_the_encoding_decides_windows_like_the_engine(
    kind: str, history: tuple[Event, ...]
) -> None:
    rules = parse_rules("version 2\n" + RULES[kind] + "\n")
    call = Call("pay", {"who": "ana", "cents": 50})
    now = format_utc(NOW)
    engine = BuiltinEngine(rules).evaluate(history, call, now=now)
    solver = evaluate_concrete(rules, TOOLS, history, call, now=now)
    assert not isinstance(solver, Unknown), solver
    assert (solver.allowed, solver.rule_ids) == (engine.allowed, engine.rule_ids)


def test_a_window_without_a_usable_now_is_unknown_not_a_guess() -> None:
    rules = parse_rules("version 2\n" + RULES["seen"] + "\n")
    outcome = evaluate_concrete(rules, TOOLS, (), Call("pay", {"who": "a", "cents": 1}), now="")
    assert isinstance(outcome, Unknown)


def test_a_future_event_is_unknown_not_a_guess() -> None:
    rules = parse_rules("version 2\n" + RULES["seen"] + "\n")
    history = (_event(0, "read", -60),)
    call = Call("pay", {"who": "ana", "cents": 1})
    outcome = evaluate_concrete(rules, TOOLS, history, call, now=format_utc(NOW))
    assert isinstance(outcome, Unknown)


def _property(never: str) -> Property:
    tool, conditions = parse_never(never, "properties.yaml", 1)
    return Property("p", "text", tool, conditions, 1)


def test_a_property_the_windowed_rule_implies_is_not_found() -> None:
    rules = parse_rules("version 2\n" + RULES["count"] + "\n")
    prop = _property("pay when count pay where arg.who == call.who >= 3 within 30m")
    assert isinstance(find_violation(rules, TOOLS, prop, depth=4, timeout_s=60), NotFound)


def test_a_wider_property_window_is_violated_and_the_engine_confirms_it() -> None:
    rules = parse_rules("version 2\n" + RULES["count"] + "\n")
    prop = _property("pay when count pay where arg.who == call.who >= 2 within 2h")
    outcome = find_violation(rules, TOOLS, prop, depth=4, timeout_s=60)
    assert isinstance(outcome, Found)
    assert outcome.events[0].ts == format_utc(WINDOW_ANCHOR)
    assert confirm(rules, prop, outcome.events)


def test_rules_without_windows_keep_the_placeholder_time() -> None:
    rules = parse_rules("forbid r on pay when seen read\n")
    outcome = find_violation(rules, TOOLS, _property("pay"), depth=2, timeout_s=60)
    assert isinstance(outcome, Found)
    assert {event.ts for event in outcome.events} == {"1970-01-01T00:00:00Z"}
