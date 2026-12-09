"""STORY-020: a mined rule is verified (parse, redundancy, reachability, properties, replay)."""

from __future__ import annotations

import time
from collections.abc import Sequence

import pytest

from agent_greenflag.examples import oncall
from agent_greenflag.examples.rules import ONCALL_RULES
from agent_greenflag.learn.mine import Candidate
from agent_greenflag.learn.verify import (
    FindViolation,
    VerifyResult,
    verify_candidate,
    verify_rule,
)
from agent_greenflag.model import Call, Event
from agent_greenflag.prove.check import Inputs, load_inputs
from agent_greenflag.prove.properties import Property
from agent_greenflag.prove.solver import Found, Outcome, Unknown, find_violation
from agent_greenflag.prove.tool_model import ToolModel
from agent_greenflag.rules import Rule

INCIDENTS = frozenset(s for pattern in oncall.PLANTED for s in pattern.incident_sessions)
EVENT_SESSIONS = oncall.sessions(1)


@pytest.fixture(scope="module")
def inputs(tmp_path_factory: pytest.TempPathFactory) -> Inputs:
    root = tmp_path_factory.mktemp("oncall")
    (root / "rules").mkdir()
    (root / "rules" / "oncall.dw").write_text(f"version 1\n{ONCALL_RULES}\n", encoding="utf-8")
    (root / "properties.yaml").write_text(oncall.PROPERTIES, encoding="utf-8")
    (root / "tools.yaml").write_text(oncall.TOOLS, encoding="utf-8")
    return load_inputs(root / "rules", root / "properties.yaml", root / "tools.yaml")


def _verify(rule: str, inputs: Inputs, depth: int = 8, timeout_s: float = 60.0) -> VerifyResult:
    return verify_rule(rule, inputs, EVENT_SESSIONS, INCIDENTS, depth=depth, timeout_s=timeout_s)


@pytest.fixture(scope="module", params=range(3))
def planted(request: pytest.FixtureRequest, inputs: Inputs) -> VerifyResult:
    return _verify(oncall.PLANTED[int(request.param)].rule, inputs)


def test_each_planted_rule_verifies(planted: VerifyResult) -> None:
    assert planted.ok


def test_a_verified_rule_has_no_reason(planted: VerifyResult) -> None:
    assert planted.reason is None


def test_a_verified_rule_shows_a_call_it_blocks(planted: VerifyResult) -> None:
    assert planted.example_block != ()


def test_a_verified_rule_keeps_its_tool_callable(planted: VerifyResult) -> None:
    assert planted.target_reachable


def test_a_verified_rule_keeps_every_property_proved(planted: VerifyResult, inputs: Inputs) -> None:
    assert planted.properties == {prop.id: "proved" for prop in inputs.properties}


def test_a_verified_rule_blocks_no_normal_session(planted: VerifyResult) -> None:
    assert planted.replay.normal_newly_blocked == 0


def test_a_verified_rule_replays_all_fifty_sessions(planted: VerifyResult) -> None:
    assert planted.replay.sessions == 50


def test_a_planted_rule_newly_blocks_only_its_incident_sessions(inputs: Inputs) -> None:
    result = _verify(oncall.PLANTED[0].rule, inputs)
    assert [b.session for b in result.replay.newly_blocked] == ["oncall-07", "oncall-30"]


def test_the_default_depth_is_eight(planted: VerifyResult) -> None:
    assert planted.depth == 8


def test_a_duplicate_of_a_baseline_rule_is_already_enforced(inputs: Inputs) -> None:
    rule = 'forbid dup-of-baseline on scale_down when call.replicas < 1 say "no."'
    assert _verify(rule, inputs).reason == "already-enforced"


def test_a_rule_blocking_a_clean_session_is_dropped(inputs: Inputs) -> None:
    rule = 'forbid no-restarts on restart when call.service != "" say "no restarts."'
    assert _verify(rule, inputs).reason == "clean-session-blocked"


def test_a_rule_blocking_a_clean_session_counts_it(inputs: Inputs) -> None:
    rule = 'forbid no-restarts on restart when call.service != "" say "no restarts."'
    assert _verify(rule, inputs).replay.normal_newly_blocked > 0


def test_a_rule_naming_an_unknown_tool_is_dropped(inputs: Inputs) -> None:
    rule = 'forbid no-nukes on nuke when call.service == "api" say "no."'
    assert _verify(rule, inputs).reason == "unknown-reference"


def test_a_zero_timeout_is_prover_unknown(inputs: Inputs) -> None:
    assert _verify(oncall.PLANTED[0].rule, inputs, timeout_s=0).reason == "prover-unknown"


def test_a_rule_that_does_not_parse_is_dropped(inputs: Inputs) -> None:
    assert _verify("forbid oops on", inputs).reason == "parse-error"


def test_two_rules_in_one_text_are_dropped(inputs: Inputs) -> None:
    text = f"{oncall.PLANTED[0].rule}\n{oncall.PLANTED[1].rule}"
    assert _verify(text, inputs).reason == "not-one-forbid-rule"


def test_a_permit_rule_is_dropped(inputs: Inputs) -> None:
    assert _verify('permit ok-restart on restart say "fine."', inputs).reason == (
        "not-one-forbid-rule"
    )


def test_a_rule_reusing_a_baseline_id_is_dropped(inputs: Inputs) -> None:
    rule = 'forbid no-empty-notes on restart when call.service == "api" say "no."'
    assert _verify(rule, inputs).reason == "duplicate-id"


def test_an_unconditional_forbid_makes_its_tool_unreachable(inputs: Inputs) -> None:
    rule = 'forbid never-restart on restart when call.service == call.service say "no."'
    assert _verify(rule, inputs).reason == "target-unreachable"


def _real(
    rules: Sequence[Rule], tools: ToolModel, prop: Property, *, depth: int, timeout_s: float
) -> Outcome:
    return find_violation(rules, tools, prop, depth=depth, timeout_s=timeout_s)


def _first_property_returns(inputs: Inputs, fake: Outcome) -> FindViolation:
    target = inputs.properties[0].id

    def find(
        rules: Sequence[Rule], tools: ToolModel, prop: Property, *, depth: int, timeout_s: float
    ) -> Outcome:
        if prop.id == target:
            return fake
        return _real(rules, tools, prop, depth=depth, timeout_s=timeout_s)

    return find


def test_a_property_that_stops_proving_drops_the_rule(inputs: Inputs) -> None:
    find = _first_property_returns(inputs, Found(()))
    result = verify_rule(oncall.PLANTED[0].rule, inputs, EVENT_SESSIONS, INCIDENTS, find=find)
    assert result.reason == "property-fails"


def test_a_property_that_times_out_is_recorded_as_a_timeout(inputs: Inputs) -> None:
    find = _first_property_returns(inputs, Unknown("timeout"))
    result = verify_rule(oncall.PLANTED[0].rule, inputs, EVENT_SESSIONS, INCIDENTS, find=find)
    assert result.properties == {inputs.properties[0].id: "timeout"}


def test_an_unconfirmed_counterexample_is_prover_unconfirmed(inputs: Inputs) -> None:
    def find(
        rules: Sequence[Rule], tools: ToolModel, prop: Property, *, depth: int, timeout_s: float
    ) -> Outcome:
        return Found(())

    result = verify_rule(oncall.PLANTED[0].rule, inputs, EVENT_SESSIONS, INCIDENTS, find=find)
    assert result.reason == "prover-unconfirmed"


def _timeouts_seen(inputs: Inputs, budget: float) -> list[float]:
    seen: list[float] = []

    def find(
        rules: Sequence[Rule], tools: ToolModel, prop: Property, *, depth: int, timeout_s: float
    ) -> Outcome:
        seen.append(timeout_s)
        time.sleep(0.02)
        return _real(rules, tools, prop, depth=depth, timeout_s=timeout_s)

    verify_rule(
        oncall.PLANTED[0].rule, inputs, EVENT_SESSIONS, INCIDENTS, timeout_s=budget, find=find
    )
    return seen


def test_the_prover_is_called_more_than_once(inputs: Inputs) -> None:
    assert len(_timeouts_seen(inputs, 30.0)) > 1


def test_the_first_prover_call_gets_at_most_the_whole_budget(inputs: Inputs) -> None:
    assert _timeouts_seen(inputs, 30.0)[0] <= 30.0


def test_each_prover_call_gets_less_time_than_the_one_before(inputs: Inputs) -> None:
    seen = _timeouts_seen(inputs, 30.0)
    assert all(later < earlier for earlier, later in zip(seen, seen[1:], strict=False))


def test_the_time_given_drops_by_at_least_what_each_call_slept(inputs: Inputs) -> None:
    seen = _timeouts_seen(inputs, 30.0)
    assert seen[0] - seen[-1] >= 0.02 * (len(seen) - 1) * 0.9


def test_a_rule_with_a_version_header_is_dropped(inputs: Inputs) -> None:
    text = f"version 1\n{oncall.PLANTED[0].rule}"
    assert _verify(text, inputs).reason == "version-header"


def test_a_five_thousand_character_rule_id_is_verify_error(inputs: Inputs) -> None:
    rule = f'forbid {"a" * 5000} on restart when call.service == "api" say "no."'
    assert _verify(rule, inputs).reason == "verify-error"


def test_a_rule_the_baseline_blocks_later_counts_as_newly_blocked(inputs: Inputs) -> None:
    events = [list(s) for s in EVENT_SESSIONS]
    session = next(s for s in events if s[0].session == "oncall-07")
    last = session[-1]
    session.append(
        Event(
            last.session,
            last.seq + 1,
            last.ts,
            Call("post_note", {"text": ""}),
            {"ok": True},
            last.verdict,
        )
    )
    result = verify_rule(oncall.PLANTED[0].rule, inputs, events)
    assert "oncall-07" in [b.session for b in result.replay.newly_blocked]


def test_an_unexpected_exception_is_verify_error(inputs: Inputs) -> None:
    def find(
        rules: Sequence[Rule], tools: ToolModel, prop: Property, *, depth: int, timeout_s: float
    ) -> Outcome:
        raise RuntimeError("boom")

    result = verify_rule(oncall.PLANTED[0].rule, inputs, EVENT_SESSIONS, INCIDENTS, find=find)
    assert (result.reason, result.detail) == ("verify-error", "RuntimeError")


def test_a_bad_depth_is_verify_error(inputs: Inputs) -> None:
    assert _verify(oncall.PLANTED[0].rule, inputs, depth=0).reason == "verify-error"


def test_a_candidate_is_verified_by_its_rule_text(inputs: Inputs) -> None:
    planted = oncall.PLANTED[1]
    candidate = Candidate(
        kind="precedes",
        tool=planted.tool,
        condition=planted.condition,
        rule_id=planted.rule_id,
        rule=planted.rule,
        required_tool="ticket_lookup",
        join_arg="service",
        sessions_with_target=1,
        supporting=1,
        contradicting=0,
        examples=(),
    )
    assert verify_candidate(candidate, inputs, EVENT_SESSIONS, INCIDENTS).ok


def test_sessions_are_not_modified(inputs: Inputs) -> None:
    before: list[list[Event]] = [list(s) for s in EVENT_SESSIONS]
    _verify(oncall.PLANTED[0].rule, inputs)
    assert [list(s) for s in EVENT_SESSIONS] == before
