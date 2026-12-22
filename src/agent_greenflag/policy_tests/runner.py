"""Run validated policy test scenarios against a rule engine, with no agent, tool or solver.

Each scenario starts from an empty history. Its setup steps run in order under the same rules
as the target call, each decided with the history built so far. A step's result joins the
history only after the rules allow the step. A denied setup step fails the scenario and is
named; its denial never counts as the target's expected denial, because the target never ran.

Time comes only from the scenario. A step with `at` is decided with that time as `now`; a
scenario without times is decided with no time, so a windowed rule would fail closed, and
check_times refuses such a scenario before anything runs. Wall time is never read.

Fail closed: an engine that raises, returns something other than a Verdict, or denies without
naming a rule gives the scenario the status error, never pass, whatever it expected.

Nothing is written: no trace, intervention, rule or proposal.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from agent_greenflag.engine import RuleEngine
from agent_greenflag.engine.builtin import clean_text
from agent_greenflag.model import Call, Event, Verdict, history_at
from agent_greenflag.policy_tests.suite import Case, Decision, Expectation, Step, Suite, SuiteError
from agent_greenflag.rules import CallTest, Rule, rule_id_key

Status = Literal["pass", "fail", "error"]


@dataclass(frozen=True)
class Outcome:
    """What the engine decided for one call: the decision, the firing rule ids and the reason."""

    decision: Decision
    rule_ids: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class SetupStop:
    """The setup step that stopped a scenario: its place in history, and why."""

    index: int
    line: int
    tool: str
    outcome: Outcome | None


@dataclass(frozen=True)
class CaseResult:
    source: str
    name: str
    line: int
    status: Status
    expected: Expectation
    actual: Outcome | None
    setup: SetupStop | None
    message: str


class _EngineFailure(Exception):
    """The engine raised or answered with something that is not a usable verdict."""


def windowed_tools(rules: Iterable[Rule]) -> frozenset[str]:
    """The tools that have a rule with a time window (`within`) on one of its look-backs."""
    return frozenset(
        rule.tool
        for rule in rules
        for condition in rule.conditions
        if not isinstance(condition, CallTest) and condition.window is not None
    )


def check_against_rules(suite: Suite, rules: Sequence[Rule]) -> None:
    """Refuse a suite the rules make meaningless. Raises SuiteError.

    An expected rule id must name a loaded rule (a typo could otherwise only ever fail). A
    scenario that calls a tool with a windowed rule must give every step a time.
    """
    known = {rule_id_key(rule.rule_id) for rule in rules}
    windowed = windowed_tools(rules)
    for case in suite.cases:
        rule = case.expect.rule
        if rule is not None and rule_id_key(rule) not in known:
            raise SuiteError(
                f"{suite.source}:{case.line}: scenario {case.name!r}: "
                f"expect.rule {clean_text(rule)!r} is not a loaded rule"
            )
        if case.timed:
            continue
        for step in case.steps:
            if step.tool in windowed:
                raise SuiteError(
                    f"{suite.source}:{step.line}: scenario {case.name!r}: "
                    f"{clean_text(step.tool)} has a rule with a time window, so every step "
                    "needs a time (at)"
                )


def run_suite(engine: RuleEngine, suite: Suite) -> list[CaseResult]:
    """Run every scenario of suite in the order written. One result per scenario."""
    return [run_case(engine, suite.source, case) for case in suite.cases]


def run_case(engine: RuleEngine, source: str, case: Case) -> CaseResult:
    """Run one scenario from an empty history and compare the target's verdict."""

    def result(
        status: Status, message: str, actual: Outcome | None = None, setup: SetupStop | None = None
    ) -> CaseResult:
        return CaseResult(
            source=source,
            name=case.name,
            line=case.line,
            status=status,
            expected=case.expect,
            actual=actual,
            setup=setup,
            message=message,
        )

    events: list[Event] = []
    for index, step in enumerate(case.history):
        where = f"setup step history[{index}] ({clean_text(step.tool)}, line {step.line})"
        try:
            outcome, verdict = _decide(engine, events, step)
        except _EngineFailure as err:
            stop = SetupStop(index=index, line=step.line, tool=step.tool, outcome=None)
            return result("error", f"{where}: {err}", setup=stop)
        if outcome.decision == "deny":
            stop = SetupStop(index=index, line=step.line, tool=step.tool, outcome=outcome)
            return result(
                "fail",
                f"{where} was denied by {', '.join(outcome.rule_ids)}, so the target never ran",
                setup=stop,
            )
        events.append(
            Event(
                session=case.name,
                seq=index,
                ts=step.at or "",
                call=Call(tool=step.tool, args=step.args),
                result=step.result if step.has_result else None,
                outcome=step.outcome,
                result_at=index + 1 if step.outcome != "pending" else None,
                verdict=verdict,
            )
        )
    try:
        actual, _ = _decide(engine, events, case.call)
    except _EngineFailure as err:
        return result("error", f"target call: {err}")
    status, message = _compare(case.expect, actual)
    return result(status, message, actual=actual)


def _decide(engine: RuleEngine, events: list[Event], step: Step) -> tuple[Outcome, Verdict]:
    call = Call(tool=step.tool, args=step.args)
    try:
        verdict = engine.evaluate(history_at(events, len(events)), call, now=step.at)
    except Exception as err:
        raise _EngineFailure(f"engine error: {type(err).__name__}") from err
    if not isinstance(verdict, Verdict):
        raise _EngineFailure(f"engine error: returned {type(verdict).__name__}, not a verdict")
    if not verdict.allowed and not verdict.rule_ids:
        raise _EngineFailure("engine error: denied without naming a rule")
    outcome = Outcome(
        decision="allow" if verdict.allowed else "deny",
        rule_ids=tuple(verdict.rule_ids),
        reason=clean_text(verdict.reason),
    )
    return outcome, verdict


def _compare(expect: Expectation, actual: Outcome) -> tuple[Status, str]:
    if actual.decision != expect.decision:
        fired = f" by {', '.join(actual.rule_ids)}" if actual.rule_ids else ""
        return "fail", f"expected {expect.decision}, got {actual.decision}{fired}"
    if expect.rule is not None:
        fired_keys = {rule_id_key(rule_id) for rule_id in actual.rule_ids}
        if rule_id_key(expect.rule) not in fired_keys:
            return (
                "fail",
                f"expected {clean_text(expect.rule)} among the firing rules, "
                f"got {', '.join(actual.rule_ids)}",
            )
    return "pass", "ok"
