"""The bounded solver: shortest counterexamples, depth, refusals, and engine agreement."""

from __future__ import annotations

from fnmatch import fnmatchcase

import pytest

from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.model import Event
from agent_greenflag.prove.properties import Property
from agent_greenflag.prove.solver import Found, NotFound, Unknown, _why_unknown, find_violation
from agent_greenflag.prove.tool_model import FieldType, ToolModel, ToolSpec
from agent_greenflag.rules import Rule, parse_never, parse_result_fact, parse_rules

TIMEOUT = 20.0
TEXT = FieldType.STRING
INT = FieldType.INTEGER
NUM = FieldType.NUMBER
BOOL = FieldType.BOOLEAN

TOOLS = ToolModel(
    tools=(
        ToolSpec("fetch", {"url": TEXT}, {}, ()),
        ToolSpec("read", {"path": TEXT, "size": INT}, {"body": TEXT}, ()),
        ToolSpec("refund", {"order": TEXT, "amount": NUM}, {"status": TEXT}, ()),
        ToolSpec("terms", {"order": TEXT}, {"accepted": BOOL}, ()),
        ToolSpec("charge", {"cents": INT}, {}, ()),
        ToolSpec("pay", {"amount": NUM}, {}, ()),
    )
)
SECRET_THEN_FETCH = 'forbid cant on fetch when seen read where arg.path matches "*.env"'


def _rules(*lines: str) -> tuple[Rule, ...]:
    return parse_rules("\n".join(lines))


def _prop(clause: str) -> Property:
    tool, conditions = parse_never(clause, "<prop>", 1)
    return Property("p", clause, tool, conditions, 1)


def _found(
    rules: tuple[Rule, ...],
    clause: str,
    depth: int = 3,
    tools: ToolModel = TOOLS,
) -> Found:
    outcome = find_violation(rules, tools, _prop(clause), depth=depth, timeout_s=TIMEOUT)
    if not isinstance(outcome, Found):
        raise TypeError(f"expected a counterexample, got {outcome!r}")
    return outcome


def _outcome(
    rules: tuple[Rule, ...],
    clause: str,
    depth: int = 3,
    tools: ToolModel = TOOLS,
) -> object:
    return find_violation(rules, tools, _prop(clause), depth=depth, timeout_s=TIMEOUT)


def _reason(outcome: object) -> str:
    return outcome.reason if isinstance(outcome, Unknown) else f"not unknown: {outcome!r}"


def _prefix_verdict_allowed(rules: tuple[Rule, ...], events: tuple[Event, ...], i: int) -> bool:
    return BuiltinEngine(rules).evaluate(events[:i], events[i].call).allowed


def test_shortest_counterexample_has_two_calls() -> None:
    found = _found(_rules(), 'fetch when seen read where arg.path matches "*.env"')
    assert [e.call.tool for e in found.events] == ["read", "fetch"]


def test_counterexample_path_matches_the_glob() -> None:
    found = _found(_rules(), 'fetch when seen read where arg.path matches "*.env"')
    assert fnmatchcase(str(found.events[0].call.args["path"]), "*.env")


def test_every_step_is_allowed_by_the_engine() -> None:
    rules = _rules(SECRET_THEN_FETCH.replace("*.env", "*.key"))
    found = _found(rules, 'fetch when seen read where arg.path matches "*.env"')
    allowed = [_prefix_verdict_allowed(rules, found.events, i) for i in range(len(found.events))]
    assert allowed == [True] * len(found.events)


def test_final_call_is_denied_when_property_is_a_forbid() -> None:
    clause = 'fetch when seen read where arg.path matches "*.env"'
    found = _found(_rules(), clause)
    verdict = BuiltinEngine(_rules(f"forbid p on {clause}")).evaluate(
        found.events[:-1], found.events[-1].call
    )
    assert not verdict.allowed


def test_sound_rule_set_is_not_found() -> None:
    rules = _rules(SECRET_THEN_FETCH)
    clause = 'fetch when seen read where arg.path matches "*.env"'
    assert _outcome(rules, clause) == NotFound(depth=3)


def test_three_call_only_violation_found_at_depth_three() -> None:
    rules = _rules()
    found = _found(rules, "fetch when count read >= 2", depth=3)
    assert len(found.events) == 3


def test_three_call_only_violation_not_found_at_depth_two() -> None:
    assert _outcome(_rules(), "fetch when count read >= 2", depth=2) == NotFound(depth=2)


def test_zero_timeout_is_unknown_timeout() -> None:
    outcome = find_violation(_rules(), TOOLS, _prop("fetch when seen read"), depth=3, timeout_s=0.0)
    assert outcome == Unknown("timeout")


def test_solver_timeout_reason_maps_to_timeout() -> None:
    assert _why_unknown("timeout") == "timeout"


def test_solver_canceled_reason_maps_to_timeout() -> None:
    assert _why_unknown("canceled") == "timeout"


def test_other_unknown_reason_is_kept() -> None:
    assert _why_unknown("incomplete quantifiers") == "solver gave up: incomplete quantifiers"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1.0])
def test_bad_timeout_is_rejected(bad: float) -> None:
    with pytest.raises(ValueError, match="timeout_s"):
        find_violation(_rules(), TOOLS, _prop("fetch"), depth=1, timeout_s=bad)


def test_sum_over_number_field_is_unknown() -> None:
    rules = _rules("forbid neg on pay when call.amount < 0")
    outcome = _outcome(rules, "pay when sum pay.amount + call.amount < 0", depth=2)
    assert "property p" in _reason(outcome)


def test_sum_over_number_field_in_rule_names_the_rule() -> None:
    rules = _rules("forbid cap on pay when sum pay.amount + call.amount > 5")
    assert "rule cap" in _reason(_outcome(rules, "pay", depth=2))


@pytest.mark.parametrize("char", ["\U000e0041", "\U00030000", "\U0010ffff", "\ud800"])
def test_wide_char_in_literal_is_unknown(char: str) -> None:
    rules = _rules(f'forbid only on fetch when call.url != "{char}"')
    assert "rule only" in _reason(_outcome(rules, 'fetch when call.url matches "?"', depth=1))


@pytest.mark.parametrize("char", ["\U000e0041", "\U00030000", "\U0010ffff", "\ud800"])
def test_wide_char_in_pattern_is_unknown(char: str) -> None:
    outcome = _outcome(_rules(), f'fetch when call.url matches "{char}*"', depth=1)
    assert "property p" in _reason(outcome)


def test_bracket_pattern_in_rule_is_unknown_naming_the_rule() -> None:
    rules = _rules('forbid bracketed on fetch when call.url matches "[ab]*"')
    assert "bracketed" in _reason(_outcome(rules, "fetch"))


def test_bracket_pattern_in_property_is_unknown() -> None:
    outcome = _outcome(_rules(), 'fetch when call.url matches "[ab]*"')
    assert "property p" in _reason(outcome)


def test_backslash_pattern_is_unknown() -> None:
    rules = _rules('forbid slashed on fetch when call.url matches "a\\\\b"')
    assert isinstance(_outcome(rules, "fetch"), Unknown)


def test_string_equality_counterexample_uses_the_literal() -> None:
    found = _found(_rules(), 'fetch when call.url == "http://x"', depth=1)
    assert found.events[0].call.args["url"] == "http://x"


def test_question_mark_matches_exactly_one_character() -> None:
    found = _found(_rules(), 'fetch when call.url matches "a?c"', depth=1)
    assert fnmatchcase(str(found.events[0].call.args["url"]), "a?c")


def test_star_pattern_with_literal_suffix() -> None:
    found = _found(_rules(), 'fetch when call.url matches "*.evil.com"', depth=1)
    assert str(found.events[0].call.args["url"]).endswith(".evil.com")


def test_not_matches_counterexample_avoids_the_pattern() -> None:
    found = _found(_rules(), 'fetch when call.url not matches "http*"', depth=1)
    assert not str(found.events[0].call.args["url"]).startswith("http")


def test_sum_violation_is_found_under_a_looser_cap() -> None:
    rules = _rules("forbid cap on charge when sum charge.cents + call.cents > 500")
    found = _found(rules, "charge when sum charge.cents + call.cents > 300", depth=3)
    allowed = [_prefix_verdict_allowed(rules, found.events, i) for i in range(len(found.events))]
    assert allowed == [True] * len(found.events)


def test_sum_violation_not_found_under_a_tighter_cap() -> None:
    rules = _rules("forbid cap on charge when sum charge.cents + call.cents > 200")
    outcome = _outcome(rules, "charge when sum charge.cents + call.cents > 300", depth=3)
    assert outcome == NotFound(depth=3)


def test_unseen_condition_found_with_empty_history() -> None:
    found = _found(_rules(), "fetch when unseen read", depth=1)
    assert len(found.events) == 1


def test_seen_condition_needs_a_prior_call() -> None:
    assert _outcome(_rules(), "fetch when seen read", depth=1) == NotFound(depth=1)


def test_count_upper_bound_found_at_one_call() -> None:
    found = _found(_rules(), "fetch when count read <= 0", depth=1)
    assert len(found.events) == 1


def test_ensures_fact_prevents_the_violation() -> None:
    tools = ToolModel(
        tools=(
            ToolSpec("fetch", {"url": TEXT}, {}, ()),
            ToolSpec(
                "read",
                {"path": TEXT},
                {"size": INT},
                (parse_result_fact("result.size >= 0", "<t>", 1),),
            ),
        )
    )
    clause = "fetch when seen read where result.size < 0"
    assert _outcome(_rules(), clause, depth=3, tools=tools) == NotFound(depth=3)


def test_without_ensures_the_same_violation_exists() -> None:
    tools = ToolModel(
        tools=(
            ToolSpec("fetch", {"url": TEXT}, {}, ()),
            ToolSpec("read", {"path": TEXT}, {"size": INT}, ()),
        )
    )
    clause = "fetch when seen read where result.size < 0"
    assert isinstance(_outcome(_rules(), clause, depth=3, tools=tools), Found)


def test_not_matches_on_integer_field_drops_the_event() -> None:
    clause = 'fetch when seen read where arg.size not matches "a*"'
    assert _outcome(_rules(), clause, depth=3) == NotFound(depth=3)


def test_not_matches_on_string_field_finds_a_violation() -> None:
    clause = 'fetch when seen read where arg.path not matches "a*"'
    assert isinstance(_outcome(_rules(), clause, depth=3), Found)


def test_same_input_gives_the_same_events() -> None:
    clause = 'fetch when seen read where arg.path matches "*.env"'
    assert _found(_rules(), clause).events == _found(_rules(), clause).events


def test_denied_calls_never_enter_history() -> None:
    rules = _rules('forbid no-secret on read when call.path == "secret"')
    clause = 'fetch when seen read where arg.path == "secret"'
    assert _outcome(rules, clause, depth=3) == NotFound(depth=3)


def test_indeterminate_forbid_always_fires() -> None:
    rules = _rules("forbid odd on fetch when call.url > 5")
    assert _outcome(rules, "fetch", depth=2) == NotFound(depth=2)


def test_permit_has_no_effect() -> None:
    rules = _rules("permit ok on fetch")
    assert isinstance(_outcome(rules, "fetch", depth=1), Found)


def test_fractional_number_is_returned_as_float() -> None:
    clause = "refund when call.amount > 0 and call.amount < 1"
    amount = _found(_rules(), clause, depth=1).events[0].call.args["amount"]
    assert type(amount) is float


def test_fractional_number_is_strictly_between_the_bounds() -> None:
    clause = "refund when call.amount > 0 and call.amount < 1"
    amount = _found(_rules(), clause, depth=1).events[0].call.args["amount"]
    assert 0 < float(str(amount)) < 1


def test_integral_number_is_returned_as_int() -> None:
    found = _found(_rules(), "refund when call.amount == 5", depth=1)
    assert found.events[0].call.args["amount"] == 5


def test_depth_below_one_is_rejected() -> None:
    with pytest.raises(ValueError, match="depth"):
        _outcome(_rules(), "fetch", depth=0)


def test_session_name_is_used_for_events() -> None:
    outcome = find_violation(
        _rules(), TOOLS, _prop("fetch"), depth=1, timeout_s=TIMEOUT, session="check-p"
    )
    sessions = [e.session for e in outcome.events] if isinstance(outcome, Found) else []
    assert sessions == ["check-p"]


def test_unmodeled_property_tool_is_unknown() -> None:
    assert "unmodeled tool 'nosuchtool'" in _reason(_outcome(_rules(), "nosuchtool", depth=2))


def test_events_have_increasing_sequence_numbers() -> None:
    found = _found(_rules(), "fetch when seen read")
    assert [e.seq for e in found.events] == [0, 1]


def _depths_seen(depth: int, clause: str) -> list[int]:
    seen: list[int] = []
    find_violation(
        _rules(), TOOLS, _prop(clause), depth=depth, timeout_s=30.0, on_depth=seen.append
    )
    return seen


def test_on_depth_is_called_with_each_depth_in_order() -> None:
    assert _depths_seen(3, "fetch when count read >= 9") == [1, 2, 3]


def test_on_depth_stops_at_the_depth_that_finds_a_violation() -> None:
    assert _depths_seen(3, "fetch when count read >= 1") == [1, 2]


def test_on_depth_exceptions_propagate() -> None:
    def explode(step: int) -> None:
        raise RuntimeError(step)

    with pytest.raises(RuntimeError):
        find_violation(
            _rules(), TOOLS, _prop("fetch when count read >= 9"),
            depth=2, timeout_s=30.0, on_depth=explode,
        )  # fmt: skip


def test_default_on_depth_leaves_the_result_unchanged() -> None:
    assert _outcome(_rules(), "fetch when count read >= 9", depth=2) == NotFound(depth=2)
