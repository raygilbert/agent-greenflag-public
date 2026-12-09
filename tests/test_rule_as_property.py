"""T41: `rule_as_property` and the public `load_inputs`."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from agent_greenflag.examples.refunds import PROPERTIES, TOOLS
from agent_greenflag.examples.rules import REFUND_RULES
from agent_greenflag.prove.check import load_inputs
from agent_greenflag.prove.properties import rule_as_property
from agent_greenflag.rules import Effect, Rule, parse_rules

NAMED = 'forbid {id} on t say "stop it"'


def _forbid_rules() -> tuple[Rule, ...]:
    return tuple(r for r in parse_rules(REFUND_RULES) if r.effect is Effect.FORBID)


def test_property_keeps_the_rule_id() -> None:
    rule = _forbid_rules()[0]
    assert rule_as_property(rule).id == rule.rule_id


def test_property_keeps_the_rule_tool() -> None:
    rule = _forbid_rules()[0]
    assert rule_as_property(rule).tool == rule.tool


def test_property_keeps_the_rule_conditions() -> None:
    rule = _forbid_rules()[0]
    assert rule_as_property(rule).conditions == rule.conditions


def test_property_keeps_the_rule_line() -> None:
    rule = _forbid_rules()[0]
    assert rule_as_property(rule).line == rule.line


def test_permit_rule_is_refused() -> None:
    permit = parse_rules("permit allow-read on read")[0]
    with pytest.raises(ValueError, match="only forbid rules"):
        rule_as_property(permit)


def test_load_inputs_returns_the_rules_of_the_folder(tmp_path: Path) -> None:
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules" / "refunds.dw").write_text(REFUND_RULES + "\n")
    (tmp_path / "properties.yaml").write_text(PROPERTIES)
    (tmp_path / "tools.yaml").write_text(TOOLS)
    inputs = load_inputs(tmp_path / "rules", tmp_path / "properties.yaml", tmp_path / "tools.yaml")
    assert {r.rule_id for r in inputs.rules} == {r.rule_id for r in parse_rules(REFUND_RULES)}


def test_text_is_the_rule_say_when_set() -> None:
    rule = parse_rules(NAMED.format(id="a-b"))[0]
    assert rule_as_property(rule).text == "stop it"


def test_text_falls_back_when_there_is_no_say() -> None:
    rule = parse_rules("forbid a-b on t")[0]
    assert rule_as_property(rule).text == "Rule a-b blocks t."


def test_dotted_rule_id_is_refused() -> None:
    rule = replace(parse_rules("forbid a-b on t")[0], rule_id="a.b")
    with pytest.raises(ValueError, match="not a valid property id"):
        rule_as_property(rule)


def test_overlong_rule_id_is_refused() -> None:
    rule = replace(parse_rules("forbid a-b on t")[0], rule_id="a" * 65)
    with pytest.raises(ValueError, match="not a valid property id"):
        rule_as_property(rule)
