"""T20 (STORY-014): public clause parsers reuse the rule line grammar."""

from __future__ import annotations

import sys
from collections.abc import Callable

import pytest

from agent_greenflag.rules import (
    MAX_NUMBER_DIGITS,
    MAX_PATTERN_CHARS,
    CallRef,
    CallTest,
    Field,
    FieldTest,
    Op,
    RuleSyntaxError,
    Seen,
    parse_never,
    parse_result_fact,
    parse_rules,
)

BAD_OPERATOR = "expected an operator such as '==' or 'matches', got 'like'"
LONG_PATTERN = "a" * (MAX_PATTERN_CHARS + 1)
PATTERN_CAP = (
    f"'matches' pattern is {MAX_PATTERN_CHARS + 1} characters, over the limit of "
    f"{MAX_PATTERN_CHARS}"
)


def _never_error(text: str) -> RuleSyntaxError:
    with pytest.raises(RuleSyntaxError) as info:
        parse_never(text, "props.yaml", 7)
    return info.value


def _fact_error(text: str) -> RuleSyntaxError:
    with pytest.raises(RuleSyntaxError) as info:
        parse_result_fact(text, "tools.yaml", 3)
    return info.value


def test_never_bare_tool_has_no_conditions() -> None:
    assert parse_never("fetch", "p", 1) == ("fetch", ())


def test_never_parses_seen_condition() -> None:
    assert parse_never("fetch when seen read", "p", 1) == (
        "fetch",
        (Seen(tool="read", tests=(), expected=True),),
    )


def test_never_parses_two_conditions_with_and() -> None:
    _, conditions = parse_never('fetch when seen read and call.url == "x"', "p", 1)
    assert conditions == (
        Seen(tool="read", tests=(), expected=True),
        CallTest(name="url", op=Op.EQ, value="x"),
    )


def test_never_allows_not_matches() -> None:
    _, conditions = parse_never('run when call.command not matches "git *"', "p", 1)
    assert conditions == (CallTest(name="command", op=Op.NOT_MATCHES, value="git *"),)


def test_never_rejects_empty_text() -> None:
    assert _never_error("").message == "missing tool name at end of line"


def test_never_rejects_trailing_junk() -> None:
    message = _never_error("fetch when seen read extra").message
    assert message == "unexpected 'extra' after the clause"


def test_never_rejects_unknown_operator() -> None:
    assert _never_error("run when call.x like 1").message == BAD_OPERATOR


def test_never_rejects_oversized_pattern() -> None:
    assert _never_error(f'run when call.x matches "{LONG_PATTERN}"').message == PATTERN_CAP


def test_never_error_carries_source_and_line() -> None:
    assert str(_never_error("")) == "props.yaml:7: missing tool name at end of line"


def test_fact_compares_result_to_call_argument() -> None:
    assert parse_result_fact("result.order == call.order", "t", 1) == FieldTest(
        field=Field(source="result", name="order"), op=Op.EQ, value=CallRef("order")
    )


def test_fact_compares_result_to_boolean_literal() -> None:
    assert parse_result_fact("result.accepted == true", "t", 1) == FieldTest(
        field=Field(source="result", name="accepted"), op=Op.EQ, value=True
    )


def test_fact_allows_not_matches() -> None:
    assert parse_result_fact('result.path not matches "*.env"', "t", 1).op is Op.NOT_MATCHES


def test_fact_rejects_empty_text() -> None:
    assert _fact_error("").message == "missing test at end of line"


def test_fact_rejects_trailing_junk() -> None:
    assert _fact_error("result.a == 1 and").message == "unexpected 'and' after the fact"


def test_fact_rejects_unknown_operator() -> None:
    assert _fact_error("result.a like 1").message == BAD_OPERATOR


def test_fact_rejects_arg_field() -> None:
    assert _fact_error("arg.a == 1").message == (
        "expected result.<name> before the operator, got arg.a"
    )


def test_fact_rejects_oversized_pattern() -> None:
    assert _fact_error(f'result.a matches "{LONG_PATTERN}"').message == PATTERN_CAP


def test_fact_error_carries_source_and_line() -> None:
    assert str(_fact_error("")) == "tools.yaml:3: missing test at end of line"


Parser = Callable[[str], object]
HOSTILE_PARSERS: dict[str, tuple[Parser, str]] = {
    "parse_rules": (lambda t: parse_rules(t, "src.dw"), "forbid r on run when call.x == {}"),
    "parse_never": (lambda t: parse_never(t, "src.dw", 1), "run when call.x == {}"),
    "parse_result_fact": (lambda t: parse_result_fact(t, "src.dw", 1), "result.x == {}"),
}
HOSTILE_VALUES = {
    "huge-int": "9" * 5000,
    "huge-float": "9" * 400 + ".5",
    "nul": "\x00",
    "esc": "\x1b",
    "unterminated-quote": '"abc',
    "trailing-tokens": "1 extra",
    "unicode-digit": "\u0663",
    "empty": "",
}


@pytest.mark.parametrize("parser_name", sorted(HOSTILE_PARSERS))
@pytest.mark.parametrize("case", sorted(HOSTILE_VALUES))
def test_hostile_value_is_a_syntax_error_with_source_and_line(parser_name: str, case: str) -> None:
    parser, template = HOSTILE_PARSERS[parser_name]
    with pytest.raises(RuleSyntaxError) as info:
        parser(template.format(HOSTILE_VALUES[case]))
    assert str(info.value).startswith("src.dw:1: ")


def test_huge_count_bound_is_a_syntax_error() -> None:
    with pytest.raises(RuleSyntaxError) as info:
        parse_never("run when count read > " + "9" * 5000, "src.dw", 1)
    assert str(info.value).startswith("src.dw:1: ")


@pytest.mark.parametrize("separator", ["\n", "\r", "\x85", "\x0b", "\x0c", "\u2028", "\u2029"])
@pytest.mark.parametrize("parser_name", ["parse_never", "parse_result_fact"])
def test_line_break_inside_a_clause_is_a_syntax_error(parser_name: str, separator: str) -> None:
    parser, template = HOSTILE_PARSERS[parser_name]
    with pytest.raises(RuleSyntaxError) as info:
        parser(template.format(f"1{separator}2"))
    assert str(info.value) == "src.dw:1: a clause must be on one line"


def test_number_digit_cap_holds_without_the_interpreter_limit() -> None:
    old = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(0)
    try:
        with pytest.raises(RuleSyntaxError) as info:
            parse_never("run when call.x == " + "9" * 100_000, "src.dw", 1)
    finally:
        sys.set_int_max_str_digits(old)
    assert str(info.value) == (
        f"src.dw:1: number '99999999999999999999...' has 100000 digits, over the limit of "
        f"{MAX_NUMBER_DIGITS}"
    )


def test_number_at_the_digit_cap_parses() -> None:
    assert parse_result_fact("result.x == " + "9" * MAX_NUMBER_DIGITS, "t", 1).value == int(
        "9" * MAX_NUMBER_DIGITS
    )
