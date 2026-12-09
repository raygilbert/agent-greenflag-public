"""Counterexamples prefer readable strings, and never at the cost of soundness."""

from __future__ import annotations

import re

import pytest

from agent_greenflag.prove import solver
from agent_greenflag.prove.properties import Property
from agent_greenflag.prove.solver import Found, find_violation
from agent_greenflag.prove.tool_model import FieldType, ToolModel, ToolSpec
from agent_greenflag.prove.witness import confirm
from agent_greenflag.rules import Rule, parse_never, parse_rules

TOOLS = ToolModel(
    tools=(
        ToolSpec("refund", {"order": FieldType.STRING, "amount": FieldType.INTEGER}, {}, ()),
        ToolSpec(
            "pay",
            {"order": FieldType.STRING, "note": FieldType.STRING, "amount": FieldType.NUMBER},
            {},
            (),
        ),
    )
)
RULES: tuple[Rule, ...] = parse_rules('forbid big on refund when call.amount > 100 say "no"')
ANY_REFUND = "refund when call.amount > 0"


def _prop(clause: str) -> Property:
    tool, conditions = parse_never(clause, "<prop>", 1)
    return Property("p", clause, tool, conditions, 1)


def _found(clause: str) -> Found:
    outcome = find_violation(RULES, TOOLS, _prop(clause), depth=2, timeout_s=20.0)
    if not isinstance(outcome, Found):
        raise TypeError(f"expected a counterexample, got {outcome!r}")
    return outcome


def test_an_unconstrained_order_reads_as_field_dash_digit() -> None:
    order = str(_found(ANY_REFUND).events[0].call.args["order"])
    assert re.fullmatch(r"order-[0-9]", order) is not None


def test_a_readable_counterexample_still_confirms_through_the_engine() -> None:
    assert confirm(RULES, _prop(ANY_REFUND), _found(ANY_REFUND).events) is True


def test_a_value_the_property_pins_is_kept_even_when_unreadable() -> None:
    assert _found('refund when call.order == ""').events[0].call.args["order"] == ""


def test_a_number_next_to_strings_stays_an_integer() -> None:
    amount = _found("pay when call.amount > 0").events[0].call.args["amount"]
    assert type(amount) is int


def test_the_value_form_is_used_when_the_field_form_cannot_hold() -> None:
    order = _found('refund when call.order == "value-3"').events[0].call.args["order"]
    assert order == "value-3"


def test_a_failed_refine_keeps_the_first_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(solver, "_refine", lambda *_args: None)
    order = str(_found(ANY_REFUND).events[0].call.args["order"])
    assert re.fullmatch(r"order-[0-9]", order) is None
