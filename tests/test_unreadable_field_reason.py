"""A rule that fires because it could not read a value says which value.

Fail closed stays: the call is still denied. The reason only adds what could not be checked, so
a misspelled argument name reads as a mistake in the rule instead of an ordinary denial.
"""

from __future__ import annotations

from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.rules import parse_rules

NOW = "2026-12-21T12:00:00Z"
ALLOWED = Verdict(allowed=True, rule_ids=(), reason="allowed")


def _engine(text: str) -> BuiltinEngine:
    return BuiltinEngine(parse_rules(text, source="t.dw"))


def _event(seq: int, tool: str, args: dict[str, object]) -> Event:
    return Event("s", seq, NOW, Call(tool, args), None, ALLOWED)


def test_a_misspelled_argument_still_denies_and_names_the_field() -> None:
    engine = _engine('forbid x on bash when call.comand matches "rm*" say "no rm"')
    verdict = engine.evaluate([], Call("bash", {"command": "ls"}), now=NOW)
    assert not verdict.allowed
    assert verdict.reason == "Denied by x: no rm (could not be checked: call.comand is missing)"


def test_a_value_of_the_wrong_type_is_named() -> None:
    engine = _engine('forbid x on refund when call.amount > 100 say "too much"')
    verdict = engine.evaluate([], Call("refund", {"amount": "lots"}), now=NOW)
    assert not verdict.allowed
    assert verdict.reason == (
        "Denied by x: too much (could not be checked: call.amount cannot be compared with >)"
    )


def test_a_missing_right_hand_call_value_is_named() -> None:
    engine = _engine("forbid x on move when call.src == call.dst")
    verdict = engine.evaluate([], Call("move", {"src": "a"}), now=NOW)
    assert verdict.reason == "denied by rule x (could not be checked: call.dst is missing)"


def test_an_ambiguous_nested_value_is_named() -> None:
    engine = _engine('version 2\nforbid x on propose when call.details.kind == "medication"')
    call = Call("propose", {"details.kind": "note", "details": {"kind": "medication"}})
    verdict = engine.evaluate([], call, now=NOW)
    assert (
        verdict.reason == "denied by rule x (could not be checked: call.details.kind is ambiguous)"
    )


def test_a_sum_names_the_amount_it_could_not_add() -> None:
    engine = _engine('forbid cap on refund when sum refund.amount + call.amount > 200 say "cap"')
    history = [_event(0, "refund", {"amount": 50})]
    verdict = engine.evaluate(history, Call("refund", {"order": "1"}), now=NOW)
    assert verdict.reason == (
        "Denied by cap: cap (could not be checked: call.amount is missing or not a number)"
    )
    history = [_event(0, "refund", {"amount": "fifty"})]
    verdict = engine.evaluate(history, Call("refund", {"amount": 10}), now=NOW)
    assert verdict.reason == (
        "Denied by cap: cap (could not be checked: an earlier refund.amount is missing or not a"
        " number)"
    )


def test_an_ordinary_denial_adds_nothing() -> None:
    engine = _engine('forbid x on bash when call.command matches "rm*" say "no rm"')
    verdict = engine.evaluate([], Call("bash", {"command": "rm -rf a"}), now=NOW)
    assert verdict.reason == "Denied by x: no rm"


def test_a_rule_that_does_not_fire_adds_nothing() -> None:
    engine = _engine('forbid x on bash when call.command matches "rm*" and call.typo == "y"')
    verdict = engine.evaluate([], Call("bash", {"command": "ls"}), now=NOW)
    assert verdict.allowed
