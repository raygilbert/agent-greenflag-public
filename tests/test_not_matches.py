"""STORY-014: `not matches` parses wherever `matches` does and negates it for strings."""

from __future__ import annotations

from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.model import Call, Verdict
from agent_greenflag.rules import (
    MAX_PATTERN_CHARS,
    CallTest,
    Field,
    FieldTest,
    Op,
    RuleSyntaxError,
    Seen,
    parse_rules,
)

CALL_RULE = 'forbid r on run when call.command not matches "git *"'
ARG_RULE = 'forbid r on fetch when seen read where arg.path not matches "*.md"'


def _decide(rule: str, command: object) -> Verdict:
    call = Call(tool="run", args={"command": command})
    return BuiltinEngine(parse_rules(rule)).evaluate([], call)


def _syntax_error(text: str) -> RuleSyntaxError:
    try:
        parse_rules(text, source="rules.dw")
    except RuleSyntaxError as error:
        return error
    raise AssertionError("expected RuleSyntaxError")


def test_a_call_condition_parses_to_not_matches() -> None:
    (rule,) = parse_rules(CALL_RULE)
    assert rule.conditions == (CallTest(name="command", op=Op.NOT_MATCHES, value="git *"),)


def test_a_where_test_parses_to_not_matches() -> None:
    (rule,) = parse_rules(ARG_RULE)
    test = FieldTest(field=Field(source="arg", name="path"), op=Op.NOT_MATCHES, value="*.md")
    assert rule.conditions == (Seen(tool="read", tests=(test,), expected=True),)


def test_not_without_matches_is_rejected() -> None:
    error = _syntax_error('forbid r on run when call.command not "x"\n')
    assert str(error) == "rules.dw:1: expected 'matches' after 'not', got '\"x\"'"


def test_not_at_end_of_line_is_rejected() -> None:
    error = _syntax_error("forbid r on run when call.command not\n")
    assert str(error) == "rules.dw:1: missing 'matches' after 'not' at end of line"


def test_not_matches_with_a_number_is_rejected() -> None:
    error = _syntax_error("forbid r on run when call.n not matches 5\n")
    assert str(error) == "rules.dw:1: 'not matches' needs a string pattern, got '5'"


def test_not_matches_pattern_over_the_cap_is_rejected() -> None:
    long = "a" * (MAX_PATTERN_CHARS + 1)
    error = _syntax_error(f'forbid r on run when call.command not matches "{long}"\n')
    assert f"'not matches' pattern is {MAX_PATTERN_CHARS + 1} characters" in str(error)


def test_a_string_that_matches_the_glob_makes_the_condition_false() -> None:
    assert _decide(CALL_RULE, "git push").allowed is True


def test_a_string_that_misses_the_glob_makes_the_condition_true() -> None:
    assert _decide(CALL_RULE, "rm -rf x").allowed is False


def test_a_number_is_indeterminate_so_the_forbid_fires() -> None:
    assert _decide(CALL_RULE, 5).allowed is False


def test_a_missing_argument_is_indeterminate_so_the_forbid_fires() -> None:
    call = Call(tool="run", args={})
    assert BuiltinEngine(parse_rules(CALL_RULE)).evaluate([], call).allowed is False
