"""STORY-020: the precedes miner finds the planted patterns and nothing else."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Collection, Mapping

import pytest

from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.examples import oncall
from agent_greenflag.learn.mine import (
    Candidate,
    UnsafeNameError,
    _parses_back,
    build_precedes_rule,
    mine_precedes,
)
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.rules import parse_rules

MODELED = frozenset(
    {
        "get_metrics",
        "health_check",
        "ticket_lookup",
        "rollback",
        "scale_down",
        "restart",
        "draft_note",
        "post_note",
    }
)
INCIDENTS = frozenset(
    ["oncall-07", "oncall-14", "oncall-22", "oncall-30", "oncall-38", "oncall-45"]
)
ROLLBACK = "unseen health_check where arg.service == call.service"
SCALE_DOWN = "unseen ticket_lookup where arg.service == call.service"


def _mine(seed: int, modeled: frozenset[str] = MODELED) -> list[Candidate]:
    return mine_precedes(oncall.sessions(seed), INCIDENTS, modeled)


@pytest.fixture(params=[1, 2])
def found(request: pytest.FixtureRequest) -> list[Candidate]:
    return _mine(int(request.param))


def test_it_finds_exactly_two_targets(found: list[Candidate]) -> None:
    assert [c.tool for c in found] == ["rollback", "scale_down"]


def test_rollback_needs_a_health_check_on_the_same_service(found: list[Candidate]) -> None:
    assert found[0].condition == ROLLBACK


def test_scale_down_needs_a_ticket_lookup_on_the_same_service(found: list[Candidate]) -> None:
    assert found[1].condition == SCALE_DOWN


def test_there_is_no_candidate_for_get_metrics(found: list[Candidate]) -> None:
    assert "get_metrics" not in {c.tool for c in found} | {c.required_tool for c in found}


def test_there_is_no_candidate_for_the_note_pair(found: list[Candidate]) -> None:
    assert {"draft_note", "post_note"} & {c.tool for c in found} == set()


def test_the_same_input_gives_the_same_candidates() -> None:
    assert _mine(1) == _mine(1)


def test_a_tool_that_is_not_modeled_is_not_proposed() -> None:
    assert [c.tool for c in _mine(1, MODELED - {"rollback"})] == ["scale_down"]


def test_a_required_tool_that_is_not_modeled_is_not_used() -> None:
    assert [c.tool for c in _mine(1, MODELED - {"health_check"})] == ["scale_down"]


def test_evidence_counts_normal_sessions_only() -> None:
    rollback = _mine(1)[0]
    assert (rollback.contradicting, rollback.supporting) == (0, rollback.sessions_with_target)


def test_examples_name_the_incident_sessions_that_break_it() -> None:
    assert _mine(1)[0].examples == ("oncall-07", "oncall-30")


def test_the_rule_id_hashes_the_rule_body() -> None:
    rule_id, _, text = build_precedes_rule("rollback", "health_check", "service")
    body = text.split(" ", 2)[2]
    assert rule_id == f"learned-precedes-{hashlib.sha256(body.encode()).hexdigest()[:8]}"


def test_the_rule_id_has_eight_hex_digits() -> None:
    rule_id = _mine(1)[0].rule_id
    assert len(rule_id.removeprefix("learned-precedes-")) == 8


def test_the_rule_text_parses_back_to_the_planted_rule(found: list[Candidate]) -> None:
    rule = parse_rules(found[0].rule)[0]
    planted = parse_rules(oncall.PLANTED[0].rule)[0]
    assert rule.conditions == planted.conditions


def test_a_candidate_without_a_join_reads_unseen_alone() -> None:
    assert build_precedes_rule("rollback", "health_check", None)[1] == "unseen health_check"


@pytest.mark.parametrize("name", ['roll"back', "roll\nback", "roll back", "", "a" * 65])
def test_a_hostile_tool_name_is_refused(name: str) -> None:
    with pytest.raises(UnsafeNameError):
        build_precedes_rule(name, "health_check", None)


def test_a_hostile_join_name_is_refused() -> None:
    with pytest.raises(UnsafeNameError):
        build_precedes_rule("rollback", "health_check", 'x" say "y')


def _event(
    session: str,
    seq: int,
    tool: str,
    args: Mapping[str, object] | None = None,
    allowed: bool = True,
) -> Event:
    return Event(session, seq, "t", Call(tool, args or {}), None, Verdict(allowed, (), ""))


def _session(name: str, *steps: tuple[str, Mapping[str, object]]) -> list[Event]:
    return [_event(name, seq, tool, args) for seq, (tool, args) in enumerate(steps)]


OPEN: tuple[str, Mapping[str, object]] = ("open", {})


def _pairs(count: int, required: str = "a", target: str = "b", **args: object) -> list[list[Event]]:
    """`count` normal sessions where `required` comes before `target`."""
    return [
        _session(f"n{i}", OPEN, (required, dict(args)), (target, dict(args))) for i in range(count)
    ]


def _breaker(target: str = "b", **args: object) -> list[Event]:
    return _session("i0", OPEN, (target, dict(args)))


def _mine_traces(
    sessions: list[list[Event]], modeled: Collection[str] = ("a", "b", "open")
) -> list[Candidate]:
    return mine_precedes(sessions, frozenset({"i0"}), modeled)


def test_hostile_names_in_the_traces_yield_no_candidate() -> None:
    bad = 'bad"tool'
    normal = _pairs(6, required="a\nb", target=bad)
    assert _mine_traces(normal + [_breaker(bad)], {bad, "a\nb", "open"}) == []


@pytest.mark.parametrize("name", ["1abc", "-x"])
def test_a_name_the_rule_grammar_cannot_parse_yields_no_candidate(name: str) -> None:
    sessions = _pairs(6, required=name) + [_breaker()]
    assert _mine_traces(sessions, {name, "b", "open"}) == []


def test_four_supporting_sessions_are_not_enough() -> None:
    assert _mine_traces([*_pairs(4), _breaker()]) == []


def test_five_supporting_sessions_give_one_candidate() -> None:
    assert [c.tool for c in _mine_traces([*_pairs(5), _breaker()])] == ["b"]


def test_a_pattern_no_incident_session_breaks_is_dropped() -> None:
    assert _mine_traces(_pairs(6)) == []


def test_denied_events_do_not_count_as_the_required_tool() -> None:
    denied = [_session(f"n{i}", OPEN, ("a", {}), ("b", {})) for i in range(5)] + [
        [_event("n9", 0, "open"), _event("n9", 1, "a", allowed=False), _event("n9", 2, "b")]
    ]
    assert _mine_traces([*denied, _breaker()]) == []


def test_denied_events_do_not_count_as_target_calls() -> None:
    sessions = [[*s, _event(s[0].session, 9, "b", allowed=False)] for s in _pairs(5)] + [
        [_event("n9", 0, "open"), _event("n9", 1, "b", allowed=False)]
    ]
    assert [c.sessions_with_target for c in _mine_traces([*sessions, _breaker()])] == [5]


def _joined(value: object, other: object) -> list[list[Event]]:
    normal = [_session(f"n{i}", OPEN, ("a", {"k": value}), ("b", {"k": other})) for i in range(6)]
    return [*normal, _breaker(k=value)]


def test_equal_strings_give_the_join_candidate() -> None:
    assert [c.join_arg for c in _mine_traces(_joined("x", "x"))] == ["k"]


def test_equal_numbers_give_the_join_candidate() -> None:
    assert [c.join_arg for c in _mine_traces(_joined(1, 1.0))] == ["k"]


@pytest.mark.parametrize(
    ("value", "other"),
    [([1], [1]), ({"x": 1}, {"x": 1}), (True, 1), (1, True), (None, None), ("1", 1)],
)
def test_values_the_engine_cannot_compare_do_not_give_the_join_candidate(
    value: object, other: object
) -> None:
    assert [c.join_arg for c in _mine_traces(_joined(value, other))] != ["k"]


def test_the_no_join_fallback_remains_when_values_cannot_be_compared() -> None:
    assert [c.join_arg for c in _mine_traces(_joined([1], [1]))] == [None]


POOL = [
    "x",
    "",
    1,
    1.0,
    0,
    True,
    False,
    None,
    [1],
    {"x": 1},
    float("nan"),
    float("inf"),
    10**400,
    2**53 + 1,
]


@pytest.mark.parametrize("value", POOL)
@pytest.mark.parametrize("other", POOL)
def test_the_join_agrees_with_the_engine(value: object, other: object) -> None:
    pair = _session("s", ("a", {"k": value}), ("b", {"k": other}))
    rule = parse_rules(build_precedes_rule("b", "a", "k").text)
    engine_allows = BuiltinEngine(rule).evaluate(pair[:1], pair[1].call).allowed
    sessions = [_session(f"n{i}", OPEN, ("a", {"k": value}), ("b", {"k": other})) for i in range(6)]
    mined = [c.join_arg for c in _mine_traces([*sessions, _breaker(k=value)])]
    assert ("k" in mined) == engine_allows


def test_a_huge_integer_argument_does_not_crash_the_miner() -> None:
    assert _mine_traces([*_pairs(5, k=10**400), _breaker(k=10**400)])[0].join_arg == "k"


def test_many_sessions_that_each_open_with_another_tool_are_mined_quickly() -> None:
    sessions = [[_event(f"s{i}", 0, f"tool{i}")] for i in range(50_000)]
    started = time.perf_counter()
    mine_precedes(sessions, frozenset(), ())
    assert time.perf_counter() - started < 2


def test_a_very_wide_trace_is_mined_quickly() -> None:
    wide = {f"arg{n}": n for n in range(1000)}
    tools = [f"t{n}" for n in range(8)]
    sessions = [_session(f"s{i}", *[(tool, wide) for tool in tools]) for i in range(200)]
    started = time.perf_counter()
    mine_precedes(sessions, frozenset({"s0"}), tools)
    assert time.perf_counter() - started < 2


def test_parse_back_refuses_text_for_another_tool() -> None:
    other = build_precedes_rule("rollback", "health_check", None)
    assert not _parses_back(other, "scale_down", "health_check", None)


def test_parse_back_refuses_text_with_another_condition() -> None:
    other = build_precedes_rule("rollback", "health_check", "service")
    assert not _parses_back(other, "rollback", "health_check", None)


def test_every_candidate_replays_over_its_normal_sessions_with_no_denial(
    found: list[Candidate],
) -> None:
    traces = [t for t in oncall.sessions(1) if t[0].session not in INCIDENTS]
    engine = BuiltinEngine([parse_rules(c.rule)[0] for c in found])
    denied = [
        e.seq
        for trace in traces
        for index, e in enumerate(trace)
        if not engine.evaluate(trace[:index], e.call).allowed
    ]
    assert denied == []


def test_one_very_long_session_is_mined_quickly() -> None:
    long = [_event("n0", 0, "open")]
    for seq in range(1, 4000):
        long += [_event("n0", 2 * seq - 1, "a", {"k": seq}), _event("n0", 2 * seq, "b", {"k": seq})]
    started = time.perf_counter()
    _mine_traces([long, *_pairs(5, k=1), _breaker(k=1)])
    assert time.perf_counter() - started < 2
