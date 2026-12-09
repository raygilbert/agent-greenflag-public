"""Rule parser: the four example rules parse to the expected shape; bad lines name file and line.

Covers the rules that STORY-001 and STORY-002 need (refund-needs-terms, refund-session-cap,
no-network-after-secret, no-force-push-main). Their gate-level specs stay pending until T5.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_greenflag.rules import (
    CallRef,
    CallTest,
    Count,
    Effect,
    Field,
    FieldTest,
    Op,
    RuleSyntaxError,
    Seen,
    Sum,
    load_rules,
    parse_rules,
)

REFUND_NEEDS_TERMS = (
    "forbid refund-needs-terms on refund when unseen terms_response "
    "where result.order == call.order and result.accepted == true"
)
REFUND_SESSION_CAP = (
    "forbid refund-session-cap on refund when sum refund.amount + call.amount > 200"
)
NO_NETWORK_AFTER_SECRET = (
    'forbid no-network-after-secret on web_fetch when seen read where arg.path matches "*.env"'
)
NO_FORCE_PUSH_MAIN = (
    'forbid no-force-push-main on bash when call.command matches "git push --force* main"'
)
EXAMPLE_RULES = "\n".join(
    (REFUND_NEEDS_TERMS, REFUND_SESSION_CAP, NO_NETWORK_AFTER_SECRET, NO_FORCE_PUSH_MAIN)
)


def _rule_ids(text: str) -> tuple[str, ...]:
    return tuple(rule.rule_id for rule in parse_rules(text))


def _syntax_error(text: str) -> RuleSyntaxError:
    with pytest.raises(RuleSyntaxError) as info:
        parse_rules(text, source="refunds.dw")
    return info.value


def test_the_four_example_rules_parse_under_their_ids() -> None:
    assert _rule_ids(EXAMPLE_RULES) == (
        "refund-needs-terms",
        "refund-session-cap",
        "no-network-after-secret",
        "no-force-push-main",
    )


def test_the_refund_terms_rule_is_a_forbid_on_refund() -> None:
    rule = parse_rules(REFUND_NEEDS_TERMS)[0]
    assert (rule.effect, rule.tool) == (Effect.FORBID, "refund")


def test_the_refund_terms_rule_looks_for_accepted_terms_on_the_same_order() -> None:
    rule = parse_rules(REFUND_NEEDS_TERMS)[0]
    assert rule.conditions == (
        Seen(
            tool="terms_response",
            tests=(
                FieldTest(Field("result", "order"), Op.EQ, CallRef("order")),
                FieldTest(Field("result", "accepted"), Op.EQ, True),
            ),
            expected=False,
        ),
    )


def test_the_session_cap_sums_prior_refunds_plus_this_one() -> None:
    rule = parse_rules(REFUND_SESSION_CAP)[0]
    assert rule.conditions == (
        Sum(
            tool="refund",
            field="amount",
            tests=(),
            plus_call="amount",
            op=Op.GT,
            bound=200,
        ),
    )


def test_the_secret_rule_matches_a_read_path_by_glob() -> None:
    rule = parse_rules(NO_NETWORK_AFTER_SECRET)[0]
    assert rule.conditions == (
        Seen(
            tool="read",
            tests=(FieldTest(Field("arg", "path"), Op.MATCHES, "*.env"),),
            expected=True,
        ),
    )


def test_the_force_push_rule_matches_the_command_by_glob() -> None:
    rule = parse_rules(NO_FORCE_PUSH_MAIN)[0]
    assert rule.conditions == (
        CallTest(name="command", op=Op.MATCHES, value="git push --force* main"),
    )


def test_a_count_condition_compares_to_a_whole_number() -> None:
    rule = parse_rules("permit a on t when count t where arg.k == 1 <= 3")[0]
    assert rule.conditions == (
        Count(
            tool="t",
            tests=(FieldTest(Field("arg", "k"), Op.EQ, 1),),
            op=Op.LE,
            bound=3,
        ),
    )


def test_a_rule_with_no_when_clause_has_no_conditions() -> None:
    rule = parse_rules("permit allow-read on read")[0]
    assert rule.conditions == ()


def test_the_rule_records_its_line_number() -> None:
    rule = parse_rules("\n# comment\n\npermit a on t\n")[0]
    assert rule.line == 4


def test_blank_lines_and_comments_are_skipped() -> None:
    assert _rule_ids("# header\n\npermit a on t\n# trailing\n") == ("a",)


def test_parsed_rules_come_back_as_a_tuple() -> None:
    assert isinstance(parse_rules(EXAMPLE_RULES), tuple)


def test_load_rules_reads_a_dw_file(tmp_path: Path) -> None:
    path = tmp_path / "refunds.dw"
    path.write_text(EXAMPLE_RULES, encoding="utf-8")
    assert tuple(rule.rule_id for rule in load_rules(path)) == _rule_ids(EXAMPLE_RULES)


def test_an_unknown_keyword_names_file_and_line() -> None:
    error = _syntax_error("permit a on t\nblock a on t\n")
    assert str(error) == "refunds.dw:2: unknown keyword 'block': expected 'permit' or 'forbid'"


def test_a_missing_tool_name_names_file_and_line() -> None:
    error = _syntax_error("permit a on t\nforbid a on\n")
    assert str(error) == "refunds.dw:2: missing tool name at end of line"


def test_a_missing_on_keyword_is_reported() -> None:
    error = _syntax_error("forbid a refund\n")
    assert str(error) == "refunds.dw:1: expected 'on' after rule id 'a'"


def test_an_unknown_condition_is_reported_with_its_word() -> None:
    error = _syntax_error("forbid a on refund when frob refund\n")
    assert str(error) == (
        "refunds.dw:1: unknown condition 'frob': expected seen, unseen, count, sum or call.<arg>"
    )


def test_a_where_test_must_name_an_arg_or_result() -> None:
    error = _syntax_error("forbid a on refund when seen terms where order == 1\n")
    assert str(error) == (
        "refunds.dw:1: expected arg.<name> or result.<name> before the operator, got 'order'"
    )


def test_a_repeated_rule_id_names_the_second_line() -> None:
    error = _syntax_error("permit a on t\npermit a on u\n")
    assert str(error) == "refunds.dw:2: duplicate rule id 'a'"


def test_matches_with_a_number_is_rejected() -> None:
    error = _syntax_error("forbid a on t when seen x where arg.n matches 5\n")
    assert str(error) == "refunds.dw:1: 'matches' needs a string pattern, got '5'"


def test_a_sum_without_a_field_is_rejected() -> None:
    error = _syntax_error("forbid a on refund when sum refund > 5\n")
    assert str(error) == "refunds.dw:1: expected tool.field after 'sum', got 'refund'"


def test_a_missing_rule_id_is_rejected() -> None:
    error = _syntax_error("forbid\n")
    assert str(error) == "refunds.dw:1: missing rule id at end of line"


def test_a_version_one_declaration_is_accepted() -> None:
    assert _rule_ids("version 1\npermit a on t\n") == ("a",)


def test_comments_and_blank_lines_may_precede_the_declaration() -> None:
    assert _rule_ids("# header\n\nversion 1\npermit a on t\n") == ("a",)


def test_a_file_with_no_declaration_is_version_one() -> None:
    assert _rule_ids("permit a on t\n") == ("a",)


def test_an_unsupported_version_names_file_and_line() -> None:
    error = _syntax_error("version 2\npermit a on t\n")
    assert str(error) == "refunds.dw:1: unsupported rule file version 2"


def test_a_version_after_the_first_rule_is_refused() -> None:
    error = _syntax_error("permit a on t\nversion 1\n")
    assert str(error) == "refunds.dw:2: version declaration must come before the first rule"


def test_a_repeated_version_declaration_is_refused() -> None:
    error = _syntax_error("version 1\nversion 1\npermit a on t\n")
    assert str(error) == "refunds.dw:2: duplicate version declaration"


def test_a_version_with_no_number_is_malformed() -> None:
    error = _syntax_error("version\npermit a on t\n")
    assert str(error) == (
        "refunds.dw:1: expected 'version' followed by a whole number, got 'version'"
    )


def test_a_version_with_a_word_for_a_number_is_malformed() -> None:
    error = _syntax_error("version abc\npermit a on t\n")
    assert str(error) == (
        "refunds.dw:1: expected 'version' followed by a whole number, got 'version abc'"
    )


MALFORMED_VERSION = "refunds.dw:1: expected 'version' followed by a whole number, got '{}'"


@pytest.mark.parametrize(
    ("version_line", "message"),
    [
        ("version 01", MALFORMED_VERSION.format("version 01")),
        ("version 1.5", MALFORMED_VERSION.format("version 1.5")),
        ("version -1", MALFORMED_VERSION.format("version -1")),
        ("version １", MALFORMED_VERSION.format("version １")),
        (
            "Version 1",
            "refunds.dw:1: unknown keyword 'Version': expected 'permit' or 'forbid'",
        ),
    ],
)
def test_a_non_canonical_version_is_refused_with_file_and_line(
    version_line: str, message: str
) -> None:
    assert str(_syntax_error(f"{version_line}\npermit a on t\n")) == message


def test_a_number_too_large_to_convert_is_refused_with_file_and_line() -> None:
    assert str(_syntax_error("version " + "9" * 5000 + "\npermit a on t\n")).startswith(
        "refunds.dw:1: unsupported rule file version 99999"
    )


def test_load_rules_names_the_file_path_in_errors(tmp_path: Path) -> None:
    path = tmp_path / "bad.dw"
    path.write_text("forbid a on refund when\n", encoding="utf-8")
    with pytest.raises(RuleSyntaxError) as info:
        load_rules(path)
    assert str(info.value) == f"{path}:1: missing condition at end of line"


def test_the_error_carries_the_line_number() -> None:
    with pytest.raises(RuleSyntaxError) as info:
        parse_rules("permit a on t\n\nblock b on t\n", source="x.dw")
    assert info.value.line == 3
