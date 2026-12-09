"""STORY-026 and STORY-027 (T53): agent_greenflag.rulediff.compare, unit checks on in-memory inputs.

Rules are parsed from text with parse_rules, sessions are built as Event lists. No files are read.
"""

from __future__ import annotations

import pytest

from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.rulediff import DiffReport, Direction, compare
from agent_greenflag.rules import Rule, parse_rules

TS = "2026-12-04T09:00:00Z"
LIMIT_100 = 'forbid refund-limit on refund when call.amount > 100 say "over the limit"\n'
LIMIT_200 = 'forbid refund-limit on refund when call.amount > 200 say "over the limit"\n'
SMALL_ONLY = 'forbid refund-limit on refund when call.amount < 50 say "over the limit"\n'
NO_OPEN_AFTER = 'forbid refund-after-open on refund when seen open say "open was used"\n'
NO_MALLORY = 'forbid no-mallory on open when call.user == "mallory" say "blocked user"\n'


def _refund(session: str, seq: int, amount: int) -> Event:
    return Event(
        session=session,
        seq=seq,
        ts=TS,
        call=Call(tool="refund", args={"amount": amount}),
        result=None,
        verdict=Verdict(allowed=True, rule_ids=(), reason=""),
    )


def _open(session: str, seq: int, user: str) -> Event:
    return Event(
        session=session,
        seq=seq,
        ts=TS,
        call=Call(tool="open", args={"user": user}),
        result=None,
        verdict=Verdict(allowed=True, rule_ids=(), reason=""),
    )


def _rules(text: str) -> tuple[Rule, ...]:
    return parse_rules(text)


def test_loosened_limit_is_more_permissive() -> None:
    report = compare(_rules(LIMIT_100), _rules(LIMIT_200), {"s1": [_refund("s1", 1, 150)]})
    assert report.direction is Direction.MORE_PERMISSIVE


def test_tightened_limit_is_less_permissive() -> None:
    report = compare(_rules(LIMIT_200), _rules(LIMIT_100), {"s1": [_refund("s1", 1, 150)]})
    assert report.direction is Direction.LESS_PERMISSIVE


def test_one_call_each_way_is_mixed() -> None:
    sessions = {
        "big": [_refund("big", 1, 150)],
        "small": [_refund("small", 1, 20)],
    }
    report = compare(_rules(LIMIT_100), _rules(SMALL_ONLY), sessions)
    assert report.direction is Direction.MIXED


def test_identical_rules_give_no_direction() -> None:
    report = compare(_rules(LIMIT_100), _rules(LIMIT_100), {"s1": [_refund("s1", 1, 150)]})
    assert report.direction is Direction.NONE


def test_identical_rules_list_no_sessions() -> None:
    report = compare(_rules(LIMIT_100), _rules(LIMIT_100), {"s1": [_refund("s1", 1, 150)]})
    assert report.sessions == ()


def test_no_sessions_give_no_direction() -> None:
    report = compare(_rules(LIMIT_100), _rules(LIMIT_200), {})
    assert report.direction is Direction.NONE


def test_session_reports_its_first_differing_call() -> None:
    events = [_refund("s1", 1, 150), _refund("s1", 2, 160)]
    report = compare(_rules(LIMIT_100), _rules(LIMIT_200), {"s1": events})
    assert report.sessions[0].seq == 1


def test_one_session_lists_once_even_with_later_differences() -> None:
    events = [_refund("s1", 1, 150), _refund("s1", 2, 160)]
    report = compare(_rules(LIMIT_100), _rules(LIMIT_200), {"s1": events})
    assert len(report.sessions) == 1


def test_position_counts_events_within_the_session() -> None:
    events = [_refund("s1", 1, 10), _refund("s1", 5, 150)]
    report = compare(_rules(LIMIT_100), _rules(LIMIT_200), {"s1": events})
    assert report.sessions[0].position == 2


def test_denied_side_is_old_when_old_denied() -> None:
    report = compare(_rules(LIMIT_100), _rules(LIMIT_200), {"s1": [_refund("s1", 1, 150)]})
    assert report.sessions[0].denied_side == "old"


def test_denied_side_is_new_when_new_denied() -> None:
    report = compare(_rules(LIMIT_200), _rules(LIMIT_100), {"s1": [_refund("s1", 1, 150)]})
    assert report.sessions[0].denied_side == "new"


def test_session_diff_carries_the_call() -> None:
    report = compare(_rules(LIMIT_100), _rules(LIMIT_200), {"s1": [_refund("s1", 1, 150)]})
    assert report.sessions[0].call == Call(tool="refund", args={"amount": 150})


def test_unaffected_session_is_not_listed() -> None:
    sessions = {
        "quiet": [_refund("quiet", 1, 10)],
        "loud": [_refund("loud", 1, 150)],
    }
    report = compare(_rules(LIMIT_100), _rules(LIMIT_200), sessions)
    assert [diff.session for diff in report.sessions] == ["loud"]


def test_sessions_are_sorted_by_id() -> None:
    sessions = {
        "b": [_refund("b", 1, 150)],
        "a": [_refund("a", 1, 150)],
    }
    report = compare(_rules(LIMIT_100), _rules(LIMIT_200), sessions)
    assert [diff.session for diff in report.sessions] == ["a", "b"]


def test_added_rule_id_is_listed() -> None:
    report = compare(_rules(LIMIT_100), _rules(LIMIT_100 + NO_MALLORY), {})
    assert report.rules.added == ("no-mallory",)


def test_removed_rule_id_is_listed() -> None:
    report = compare(_rules(LIMIT_100 + NO_MALLORY), _rules(LIMIT_100), {})
    assert report.rules.removed == ("no-mallory",)


def test_changed_rule_id_is_listed() -> None:
    report = compare(_rules(LIMIT_100), _rules(LIMIT_200), {})
    assert report.rules.changed == ("refund-limit",)


def test_moving_a_rule_to_another_line_is_not_a_change() -> None:
    report = compare(_rules(LIMIT_100), _rules("\n\n" + LIMIT_100), {})
    assert report.rules.changed == ()


def test_rule_ids_are_sorted() -> None:
    report = compare(_rules(LIMIT_100), _rules(LIMIT_100 + NO_MALLORY + NO_OPEN_AFTER), {})
    assert report.rules.added == ("no-mallory", "refund-after-open")


def test_identical_reports_are_equal() -> None:
    sessions = {"s1": [_refund("s1", 1, 150)]}
    first: DiffReport = compare(_rules(LIMIT_100), _rules(LIMIT_200), sessions)
    second: DiffReport = compare(_rules(LIMIT_100), _rules(LIMIT_200), sessions)
    assert first == second


def test_look_back_can_add_a_direction_the_first_difference_lacks() -> None:
    # The new no-mallory rule denies the open, so the refund that the old look-back denied is
    # allowed under the new rules. The open alone is less permissive. The refund is more.
    sessions = {
        "s1": [_open("s1", 1, "mallory"), _refund("s1", 2, 10)],
    }
    report = compare(_rules(NO_OPEN_AFTER), _rules(NO_OPEN_AFTER + NO_MALLORY), sessions)
    assert report.direction is Direction.MIXED


def test_look_back_difference_is_reported_at_the_first_call() -> None:
    sessions = {
        "s1": [_open("s1", 1, "mallory"), _refund("s1", 2, 10)],
    }
    report = compare(_rules(NO_OPEN_AFTER), _rules(NO_OPEN_AFTER + NO_MALLORY), sessions)
    assert report.sessions[0].position == 1


def test_duplicate_rule_id_in_one_set_is_refused() -> None:
    with pytest.raises(ValueError, match="duplicate rule id"):
        compare(_rules(LIMIT_100) + _rules(LIMIT_200), _rules(LIMIT_100), {})


def test_report_counts_the_sessions_replayed() -> None:
    sessions = {"s1": [_refund("s1", 1, 150)], "s2": [_refund("s2", 1, 20)]}
    report = compare(_rules(LIMIT_100), _rules(LIMIT_200), sessions)
    assert report.sessions_replayed == 2


def test_report_counts_every_call_replayed() -> None:
    sessions = {
        "s1": [_refund("s1", 1, 150), _refund("s1", 2, 20)],
        "s2": [_refund("s2", 1, 20)],
    }
    report = compare(_rules(LIMIT_100), _rules(LIMIT_200), sessions)
    assert report.calls_replayed == 3


def test_a_session_with_no_calls_counts_as_replayed() -> None:
    report = compare(_rules(LIMIT_100), _rules(LIMIT_200), {"empty": []})
    assert report.sessions_replayed == 1
