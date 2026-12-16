"""STORY-031 and STORY-032: `within` parses only in version 2 and the engine applies it exactly."""

from __future__ import annotations

import pytest

from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.rules import Count, RuleSyntaxError, Seen, Sum, parse_rules

SEEN = "version 2\nforbid r on send when seen read within 10m\n"
UNSEEN = "version 2\nforbid r on send when unseen read within 10m\n"


def _read(ts: str, allowed: bool = True) -> Event:
    verdict = Verdict(allowed=allowed, rule_ids=(), reason="")
    return Event("s", 0, ts, Call("read", {}), None, verdict)


def _decide(rules: str, history: list[Event], now: str | None) -> Verdict:
    return BuiltinEngine(parse_rules(rules)).evaluate(history, Call("send", {}), now=now)


class TestParsing:
    @pytest.mark.parametrize(
        ("window", "seconds"), [("30s", 30), ("10m", 600), ("2h", 7_200), ("366d", 31_622_400)]
    )
    def test_each_unit_becomes_seconds(self, window: str, seconds: int) -> None:
        (rule,) = parse_rules(f"version 2\nforbid r on t when seen u within {window}\n")
        assert rule.conditions == (Seen("u", (), True, seconds),)

    def test_count_and_sum_take_a_window_after_the_bound(self) -> None:
        text = (
            "version 2\n"
            "forbid r on t when count u >= 2 within 1h and sum u.n + call.n > 5 within 1d\n"
        )
        (rule,) = parse_rules(text)
        assert isinstance(rule.conditions[0], Count)
        assert rule.conditions[0].window == 3_600
        assert isinstance(rule.conditions[1], Sum)
        assert rule.conditions[1].window == 86_400

    def test_a_where_clause_ends_before_within(self) -> None:
        (rule,) = parse_rules('version 2\nforbid r on t when seen u where arg.a == "x" within 5m\n')
        condition = rule.conditions[0]
        assert isinstance(condition, Seen)
        assert (len(condition.tests), condition.window) == (1, 300)

    def test_a_condition_without_within_has_no_window(self) -> None:
        (rule,) = parse_rules("version 2\nforbid r on t when seen u\n")
        assert rule.conditions == (Seen("u", (), True),)

    def test_within_in_a_file_with_no_version_needs_version_2(self) -> None:
        with pytest.raises(RuleSyntaxError, match="'within' needs version 2"):
            parse_rules("forbid r on t when seen u within 1h\n")

    @pytest.mark.parametrize("window", ["1 h", "1w", "h", "1.5h", '"1h"'])
    def test_a_malformed_window_is_refused(self, window: str) -> None:
        with pytest.raises(RuleSyntaxError):
            parse_rules(f"version 2\nforbid r on t when seen u within {window}\n")

    def test_a_window_past_366_days_is_refused(self) -> None:
        with pytest.raises(RuleSyntaxError, match="over the limit of 366d"):
            parse_rules("version 2\nforbid r on t when seen u within 367d\n")


class TestTheEngine:
    def test_an_event_inside_the_window_counts(self) -> None:
        verdict = _decide(SEEN, [_read("2026-12-04T10:00:00Z")], "2026-12-04T10:05:00Z")
        assert not verdict.allowed

    def test_the_edge_is_inclusive(self) -> None:
        verdict = _decide(SEEN, [_read("2026-12-04T10:00:00Z")], "2026-12-04T10:10:00Z")
        assert not verdict.allowed

    def test_one_second_past_the_edge_does_not_count(self) -> None:
        verdict = _decide(SEEN, [_read("2026-12-04T10:00:00Z")], "2026-12-04T10:10:01Z")
        assert verdict.allowed

    def test_an_offset_and_a_fraction_are_read_as_the_same_instant(self) -> None:
        verdict = _decide(SEEN, [_read("2026-12-04T05:00:00.5-05:00")], "2026-12-04T10:10:00Z")
        assert not verdict.allowed

    def test_a_denied_event_never_counts(self) -> None:
        history = [_read("2026-12-04T10:00:00Z", allowed=False)]
        assert _decide(SEEN, history, "2026-12-04T10:05:00Z").allowed

    @pytest.mark.parametrize("stamp", ["", "yesterday", "2026-12-04T10:00:00"])
    def test_an_unusable_event_time_fails_closed(self, stamp: str) -> None:
        verdict = _decide(UNSEEN, [_read(stamp)], "2026-12-04T10:05:00Z")
        assert not verdict.allowed
        assert "timestamp" in verdict.reason

    def test_a_future_event_fails_closed(self) -> None:
        verdict = _decide(SEEN, [_read("2026-12-04T11:00:00Z")], "2026-12-04T10:05:00Z")
        assert not verdict.allowed

    def test_no_now_fails_closed_and_names_the_clock(self) -> None:
        verdict = _decide(UNSEEN, [_read("2026-12-04T10:00:00Z")], None)
        assert not verdict.allowed
        assert "clock" in verdict.reason

    def test_an_unreadable_now_names_the_call(self) -> None:
        verdict = _decide(UNSEEN, [], "soon")
        assert "this call has no usable timestamp" in verdict.reason

    def test_an_unwindowed_rule_ignores_time(self) -> None:
        rules = "forbid r on send when unseen read\n"
        assert _decide(rules, [_read("garbage")], None).allowed

    def test_a_time_problem_on_a_non_matching_event_is_ignored(self) -> None:
        other = Event("s", 0, "", Call("write", {}), None, Verdict(True, (), ""))
        verdict = _decide(SEEN, [other], "2026-12-04T10:05:00Z")
        assert verdict.allowed
