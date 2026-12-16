"""Nested arguments: `arg.details.kind` and `call.details.kind` reach into nested mappings.

The engine walks nested mappings, tools.yaml can declare `details.kind`, and the prover encodes
and reports nested arguments the same way the engine reads them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_greenflag.engine.builtin import AMBIGUOUS, BuiltinEngine, lookup
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.prove.properties import Property
from agent_greenflag.prove.solver import Found, Unknown, evaluate_concrete, find_violation
from agent_greenflag.prove.tool_model import FieldType, ToolModel, ToolModelError, load_tools
from agent_greenflag.prove.witness import confirm
from agent_greenflag.rules import parse_never, parse_rules

PROPOSE = (
    'forbid meds-need-list on propose when call.details.kind == "medication" '
    "and unseen med_list where arg.circle == call.circle "
    'say "read the medication list for {call.circle} before changing {call.details.kind}"\n'
)


def _proposal(kind: str, circle: str = "mom") -> Call:
    return Call("propose", {"circle": circle, "details": {"kind": kind, "dose": "5mg"}})


def _read_list(circle: str) -> Event:
    verdict = Verdict(allowed=True, rule_ids=(), reason="")
    return Event("s", 0, "", Call("med_list", {"circle": circle}), None, verdict)


class TestLookup:
    def test_walks_nested_mappings(self) -> None:
        assert lookup({"details": {"kind": "a"}}, "details.kind") == "a"

    def test_reads_a_flat_dotted_key(self) -> None:
        assert lookup({"details.kind": "a"}, "details.kind") == "a"

    def test_agreeing_flat_and_nested_values_are_fine(self) -> None:
        assert lookup({"details.kind": "a", "details": {"kind": "a"}}, "details.kind") == "a"

    def test_disagreeing_flat_and_nested_values_are_ambiguous(self) -> None:
        values = {"details.kind": "a", "details": {"kind": "b"}}
        assert lookup(values, "details.kind") is AMBIGUOUS

    @pytest.mark.parametrize(
        "values", [{}, {"details": "a"}, {"details": {"other": 1}}, {"details": ["kind"]}]
    )
    def test_a_missing_path_is_none(self, values: dict[str, object]) -> None:
        assert lookup(values, "details.kind") is None


class TestTheEngine:
    def _decide(self, call: Call, history: list[Event]) -> Verdict:
        return BuiltinEngine(parse_rules(PROPOSE)).evaluate(history, call)

    def test_a_medication_change_without_reading_the_list_is_denied(self) -> None:
        verdict = self._decide(_proposal("medication"), [])
        assert not verdict.allowed
        assert "for mom before changing medication" in verdict.reason

    def test_reading_the_list_for_that_circle_allows_it(self) -> None:
        assert self._decide(_proposal("medication"), [_read_list("mom")]).allowed

    def test_reading_another_circles_list_does_not(self) -> None:
        assert not self._decide(_proposal("medication"), [_read_list("dad")]).allowed

    def test_another_kind_of_proposal_is_not_touched(self) -> None:
        assert self._decide(_proposal("blood_pressure"), []).allowed

    def test_an_ambiguous_kind_fails_closed(self) -> None:
        call = Call(
            "propose",
            {"circle": "mom", "details.kind": "note", "details": {"kind": "medication"}},
        )
        assert not self._decide(call, []).allowed

    def test_a_where_clause_reads_nested_earlier_arguments(self) -> None:
        rules = parse_rules(
            'forbid r on confirm when unseen propose where arg.details.kind == "medication"\n'
        )
        verdict = Verdict(allowed=True, rule_ids=(), reason="")
        earlier = Event("s", 0, "", _proposal("medication"), None, verdict)
        engine = BuiltinEngine(rules)
        assert engine.evaluate([earlier], Call("confirm", {})).allowed
        assert not engine.evaluate([], Call("confirm", {})).allowed


TOOLS_YAML = """schema_version: 2
tools:
  - name: med_list
    args:
      circle: string
  - name: propose
    args:
      circle: string
      details.kind: string
"""


class TestTheProver:
    def _model(self, tmp_path: Path, text: str = TOOLS_YAML) -> ToolModel:
        (tmp_path / "tools.yaml").write_text(text, encoding="utf-8")
        return load_tools(tmp_path / "tools.yaml")

    def test_tools_yaml_declares_a_nested_field(self, tmp_path: Path) -> None:
        spec = self._model(tmp_path).lookup("propose")
        assert spec is not None
        assert spec.args["details.kind"] is FieldType.STRING

    def test_a_field_and_a_field_inside_it_are_refused(self, tmp_path: Path) -> None:
        text = TOOLS_YAML + "      details: string\n"
        with pytest.raises(ToolModelError, match="cannot both be declared"):
            self._model(tmp_path, text)

    def test_the_encoding_reads_nested_values_like_the_engine(self, tmp_path: Path) -> None:
        rules = parse_rules(PROPOSE)
        tools = self._model(tmp_path)
        for kind, history in [("medication", []), ("medication", [_read_list("mom")]), ("x", [])]:
            call = Call("propose", {"circle": "mom", "details": {"kind": kind}})
            engine = BuiltinEngine(rules).evaluate(history, call)
            solver = evaluate_concrete(rules, tools, history, call)
            assert not isinstance(solver, Unknown), solver
            assert (solver.allowed, solver.rule_ids) == (engine.allowed, engine.rule_ids)

    def test_an_undeclared_nested_field_is_unknown_not_a_guess(self, tmp_path: Path) -> None:
        call = Call("propose", {"circle": "mom", "details": {"kind": "x", "dose": "5mg"}})
        outcome = evaluate_concrete(parse_rules(PROPOSE), self._model(tmp_path), [], call)
        assert isinstance(outcome, Unknown)

    def test_a_counterexample_has_nested_arguments_the_engine_confirms(
        self, tmp_path: Path
    ) -> None:
        tool, conditions = parse_never(
            'propose when call.details.kind == "medication"', "properties.yaml", 1
        )
        prop = Property("p", "text", tool, conditions, 1)
        rules = parse_rules("forbid r on propose when unseen med_list\n")
        outcome = find_violation(rules, self._model(tmp_path), prop, depth=3, timeout_s=60)
        assert isinstance(outcome, Found)
        last = outcome.events[-1].call.args
        assert last["details"] == {"kind": "medication"}
        assert confirm(rules, prop, outcome.events)
