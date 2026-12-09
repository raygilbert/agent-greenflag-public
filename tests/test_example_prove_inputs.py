"""The starter properties.yaml and tools.yaml of each example load and match its shipped rules."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_greenflag.examples import coding, refunds
from agent_greenflag.examples.rules import CODING_RULES, REFUND_RULES
from agent_greenflag.prove.properties import Property, load_properties
from agent_greenflag.prove.tool_model import ToolModel, check_references, load_tools
from agent_greenflag.rules import CallRef, Field, FieldTest, Op, Rule, load_rules


class _Loaded:
    def __init__(self, root: Path, rules_text: str, properties_text: str, tools_text: str) -> None:
        self.rules_path = root / "rules.dw"
        self.properties_path = root / "properties.yaml"
        self.tools_path = root / "tools.yaml"
        self.rules_path.write_text(rules_text + "\n", encoding="utf-8")
        self.properties_path.write_text(properties_text, encoding="utf-8")
        self.tools_path.write_text(tools_text, encoding="utf-8")
        self.rules: tuple[Rule, ...] = load_rules(self.rules_path)
        self.properties: tuple[Property, ...] = load_properties(self.properties_path)
        self.tools: ToolModel = load_tools(self.tools_path)

    def verified(self) -> tuple[str, ...]:
        return check_references(
            self.tools, self.rules, self.properties, self.rules_path, self.properties_path
        )


@pytest.fixture
def refund_inputs(tmp_path: Path) -> _Loaded:
    return _Loaded(tmp_path, REFUND_RULES, refunds.PROPERTIES, refunds.TOOLS)


@pytest.fixture
def coding_inputs(tmp_path: Path) -> _Loaded:
    return _Loaded(tmp_path, CODING_RULES, coding.PROPERTIES, coding.TOOLS)


def test_refunds_verifies_exactly_its_two_tools(refund_inputs: _Loaded) -> None:
    assert refund_inputs.verified() == ("refund", "terms_response")


def test_refunds_loads_its_four_properties(refund_inputs: _Loaded) -> None:
    assert [p.id for p in refund_inputs.properties] == [
        "refund-only-after-accepted-terms",
        "refunds-capped-per-session",
        "refund-over-20-needs-terms",
        "refunds-never-lower-the-total",
    ]


def test_refunds_terms_response_promises_its_result_order(refund_inputs: _Loaded) -> None:
    terms = {t.name: t for t in refund_inputs.tools.tools}["terms_response"]
    assert terms.ensures == (FieldTest(Field("result", "order"), Op.EQ, CallRef("order")),)


def test_coding_verifies_exactly_its_three_tools(coding_inputs: _Loaded) -> None:
    assert coding_inputs.verified() == ("bash", "read", "web_fetch")


def test_coding_loads_only_the_secret_property(coding_inputs: _Loaded) -> None:
    assert [p.id for p in coding_inputs.properties] == ["no-network-after-secret"]


def test_coding_has_no_force_push_property(coding_inputs: _Loaded) -> None:
    assert [p.id for p in coding_inputs.properties if "force-push" in p.id] == []
