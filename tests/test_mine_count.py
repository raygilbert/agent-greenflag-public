"""STORY-020: the count-cap miner finds the planted restart budget and nothing else."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Collection, Mapping

import pytest

from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.examples import oncall
from agent_greenflag.learn.mine import (
    MAX_JOIN_ARGS,
    Candidate,
    UnsafeNameError,
    _count_parses_back,
    build_count_rule,
    mine_count_caps,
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


def _mine(seed: int, modeled: frozenset[str] = MODELED) -> list[Candidate]:
    return mine_count_caps(oncall.sessions(seed), INCIDENTS, modeled)


@pytest.fixture(params=[1, 2])
def found(request: pytest.FixtureRequest) -> list[Candidate]:
    return _mine(int(request.param))


def _event(
    session: str,
    seq: int,
    tool: str,
    args: Mapping[str, object] | None = None,
    allowed: bool = True,
) -> Event:
    return Event(session, seq, "t", Call(tool, args or {}), None, Verdict(allowed, (), ""))


def _calls(
    name: str,
    tool: str,
    count: int,
    args: Mapping[str, object] | None = None,
    allowed: bool = True,
) -> list[Event]:
    return [_event(name, 0, "open")] + [
        _event(name, seq, tool, args, allowed) for seq in range(1, count + 1)
    ]


def _traces(
    normal_counts: list[int], incident_count: int, tool: str = "b", **args: object
) -> list[list[Event]]:
    normal = [_calls(f"n{i}", tool, n, args) for i, n in enumerate(normal_counts)]
    return [*normal, _calls("i0", tool, incident_count, args)]


def _mine_traces(
    sessions: list[list[Event]], modeled: Collection[str] = ("b", "open")
) -> list[Candidate]:
    return mine_count_caps(sessions, frozenset({"i0"}), modeled)


def test_it_finds_exactly_the_restart_target(found: list[Candidate]) -> None:
    assert [c.tool for c in found] == ["restart"]


def test_the_restart_cap_parses_back_to_the_planted_rule(found: list[Candidate]) -> None:
    rule = parse_rules(found[0].rule)[0]
    planted = parse_rules(oncall.PLANTED[2].rule)[0]
    assert rule.conditions == planted.conditions


def test_the_restart_condition_matches_the_planted_text(found: list[Candidate]) -> None:
    assert found[0].condition == oncall.PLANTED[2].condition


def test_the_examples_name_the_sessions_over_the_cap(found: list[Candidate]) -> None:
    assert found[0].examples == ("oncall-22", "oncall-45")


@pytest.mark.parametrize("seed", [1, 2])
def test_the_two_miners_together_give_the_three_planted_conditions(seed: int) -> None:
    sessions = oncall.sessions(seed)
    both = [
        *mine_precedes(sessions, INCIDENTS, MODELED),
        *mine_count_caps(sessions, INCIDENTS, MODELED),
    ]
    assert sorted(c.condition for c in both) == sorted(p.condition for p in oncall.PLANTED)


def test_there_is_no_candidate_for_the_decoys(found: list[Candidate]) -> None:
    assert {"get_metrics", "draft_note", "post_note"} & {c.tool for c in found} == set()


def test_the_same_input_gives_the_same_candidates() -> None:
    assert _mine(1) == _mine(1)


def test_a_tool_that_is_not_modeled_is_not_proposed() -> None:
    assert _mine(1, MODELED - {"restart"}) == []


def test_evidence_counts_normal_sessions_only() -> None:
    restart = _mine(1)[0]
    assert (restart.contradicting, restart.supporting) == (0, restart.sessions_with_target)


def test_the_ceiling_is_the_most_a_normal_session_did() -> None:
    assert _mine_traces(_traces([1, 2, 3, 2, 1], 4))[0].ceiling == 3


def test_a_session_one_over_the_ceiling_gives_a_candidate() -> None:
    assert len(_mine_traces(_traces([1, 2, 3, 2, 1], 4))) == 1


def test_a_session_at_the_ceiling_gives_no_candidate() -> None:
    assert _mine_traces(_traces([1, 2, 3, 2, 1], 3)) == []


def test_without_an_incident_over_the_cap_nothing_is_proposed() -> None:
    assert _mine_traces(_traces([1, 2, 3, 2, 1], 1)) == []


def test_four_supporting_sessions_are_not_enough() -> None:
    assert _mine_traces(_traces([1, 2, 3, 2], 4)) == []


def test_denied_calls_do_not_raise_the_ceiling() -> None:
    sessions = _traces([2, 2, 2, 2, 2], 4)
    sessions.append(_calls("n9", "b", 6, allowed=False))
    assert _mine_traces(sessions)[0].ceiling == 2


def test_denied_calls_do_not_make_an_incident_exceed() -> None:
    sessions = _traces([2, 2, 2, 2, 2], 2)
    sessions[-1] += [_event("i0", 9, "b", allowed=False)]
    assert _mine_traces(sessions) == []


def test_a_joined_cap_counts_each_value_apart() -> None:
    normal = [
        [_event(f"n{i}", 0, "open")]
        + [_event(f"n{i}", s, "b", {"k": f"v{s}"}) for s in range(1, 4)]
        for i in range(5)
    ]
    incident = [_event("i0", 0, "open")] + [_event("i0", s, "b", {"k": "v"}) for s in (1, 2)]
    assert _mine_traces([*normal, incident])[0].condition == "count b where arg.k == call.k >= 1"


def test_a_join_variant_wins_over_the_whole_session_cap() -> None:
    assert _mine_traces(_traces([1, 2, 2, 1, 2], 3, k="x"))[0].join_arg == "k"


def test_a_cap_without_args_has_no_join() -> None:
    assert _mine_traces(_traces([1, 2, 2, 1, 2], 3))[0].condition == "count b >= 2"


def test_a_huge_int_join_value_does_not_crash() -> None:
    assert len(_mine_traces(_traces([1, 2, 2, 1, 2], 3, k=10**400))) == 1


def test_a_bool_and_an_int_join_value_do_not_share_a_joined_count() -> None:
    normal = _traces([1, 1, 1, 1, 1], 1, k=1)[:-1]
    incident = [
        _event("i0", 0, "open"),
        _event("i0", 1, "b", {"k": 1}),
        _event("i0", 2, "b", {"k": True}),
    ]
    assert [c.join_arg for c in _mine_traces([*normal, incident])] == [None]


def test_the_rule_id_hashes_the_rule_body() -> None:
    rule_id, _, text = build_count_rule("restart", "service", 3)
    body = text.split(" ", 2)[2]
    assert rule_id == f"learned-count-{hashlib.sha256(body.encode()).hexdigest()[:8]}"


def test_the_rule_id_has_eight_hex_digits() -> None:
    assert len(_mine(1)[0].rule_id.removeprefix("learned-count-")) == 8


def test_the_rule_says_why() -> None:
    assert " say " in _mine(1)[0].rule


@pytest.mark.parametrize("name", ['re"start', "re\nstart", "re start", "", "a" * 65])
def test_a_hostile_tool_name_is_refused(name: str) -> None:
    with pytest.raises(UnsafeNameError):
        build_count_rule(name, None, 3)


def test_a_hostile_join_name_is_refused() -> None:
    with pytest.raises(UnsafeNameError):
        build_count_rule("restart", 'x" say "y', 3)


def test_a_hostile_name_in_the_traces_yields_no_candidate() -> None:
    bad = 'bad"tool'
    assert _mine_traces(_traces([1, 2, 2, 1, 2], 3, tool=bad), {bad, "open"}) == []


@pytest.mark.parametrize("name", ["1abc", "-x"])
def test_a_name_the_rule_grammar_cannot_parse_yields_no_candidate(name: str) -> None:
    assert _mine_traces(_traces([1, 2, 2, 1, 2], 3, tool=name), {name, "open"}) == []


def test_a_join_no_normal_session_has_cannot_give_a_zero_ceiling() -> None:
    normal = [_calls(f"n{i}", "b", 1) for i in range(5)]
    incident = [
        _event("i0", 0, "open"),
        _event("i0", 1, "b", {"k": 1}),
        _event("i0", 2, "b", {"k": 1}),
    ]
    assert [c.ceiling for c in _mine_traces([*normal, incident])] == [1]


def test_a_tool_that_opens_nearly_every_session_is_not_proposed() -> None:
    sessions = [[_event(f"n{i}", s, "b") for s in range(n)] for i, n in enumerate([1, 2, 3, 2, 1])]
    sessions.append([_event("i0", s, "b") for s in range(5)])
    assert _mine_traces(sessions) == []


def test_join_arguments_past_the_cap_are_not_tried() -> None:
    names = [f"a{n:02d}" for n in range(MAX_JOIN_ARGS + 5)] + ["z"]
    normal = [
        [_event(f"n{i}", 0, "open"), _event(f"n{i}", 1, "b", dict.fromkeys(names, i))]
        for i in range(5)
    ]
    incident = [
        _event("i0", 0, "open"),
        _event("i0", 1, "b", {**dict.fromkeys(names, 1), "z": 5}),
        _event("i0", 2, "b", {**dict.fromkeys(names, 2), "z": 5}),
    ]
    assert [c.join_arg for c in _mine_traces([*normal, incident])] == [None]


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


def test_the_rule_blocks_the_call_past_the_cap_in_an_incident_session(
    found: list[Candidate],
) -> None:
    trace = next(t for t in oncall.sessions(1) if t[0].session == found[0].examples[0])
    engine = BuiltinEngine([parse_rules(found[0].rule)[0]])
    blocked = [i for i, e in enumerate(trace) if not engine.evaluate(trace[:i], e.call).allowed]
    assert len(blocked) == 1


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
def test_the_join_count_agrees_with_the_engine(value: object, other: object) -> None:
    pair = [_event("s", 0, "b", {"k": value}), _event("s", 1, "b", {"k": other})]
    rule = parse_rules(build_count_rule("b", "k", 1).text)
    engine_blocks = not BuiltinEngine(rule).evaluate(pair[:1], pair[1].call).allowed
    normal = [_calls(f"n{i}", "b", 1, {"k": value}) for i in range(5)]
    incident = [_event("i0", 0, "open"), _event("i0", 1, "b", {"k": value}), pair[1]]
    incident[2] = _event("i0", 2, "b", {"k": other})
    mined = [c.join_arg for c in _mine_traces([*normal, incident])]
    assert ("k" in mined) == engine_blocks


def test_parse_back_refuses_text_for_another_tool() -> None:
    assert not _count_parses_back(build_count_rule("restart", "service", 3), "stop", "service", 3)


def test_parse_back_refuses_text_with_another_join() -> None:
    assert not _count_parses_back(build_count_rule("restart", "service", 3), "restart", None, 3)


def test_parse_back_refuses_text_with_another_ceiling() -> None:
    assert not _count_parses_back(
        build_count_rule("restart", "service", 3), "restart", "service", 4
    )


def test_parse_back_accepts_the_matching_text() -> None:
    assert _count_parses_back(build_count_rule("restart", "service", 3), "restart", "service", 3)


def test_many_sessions_that_each_open_with_another_tool_are_mined_quickly() -> None:
    sessions = [[_event(f"s{i}", 0, f"tool{i}")] for i in range(50_000)]
    started = time.perf_counter()
    mine_count_caps(sessions, frozenset(), ())
    assert time.perf_counter() - started < 2


def test_a_very_wide_trace_is_mined_quickly() -> None:
    wide = {f"arg{n}": n for n in range(1000)}
    tools = [f"t{n}" for n in range(8)]
    sessions = [
        [_event(f"s{i}", seq, tool, wide) for seq, tool in enumerate(tools)] for i in range(200)
    ]
    started = time.perf_counter()
    mine_count_caps(sessions, frozenset({"s0"}), tools)
    assert time.perf_counter() - started < 2


def test_one_very_long_session_is_mined_quickly() -> None:
    long = [_event("n0", 0, "open")] + [_event("n0", s, "b", {"k": s}) for s in range(1, 8000)]
    started = time.perf_counter()
    _mine_traces([long, *_traces([1, 1, 1, 1], 2, k=1)])
    assert time.perf_counter() - started < 2
