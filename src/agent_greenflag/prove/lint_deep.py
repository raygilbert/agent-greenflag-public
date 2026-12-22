"""`greenflag lint --deep`: bounded solver questions about each forbid rule.

Runs only after the fast pass found every rule file parsed, no id used twice and every rule's
names and types declared in a tools.yaml that loaded; otherwise it asks nothing and the run exits
2, because an answer about rules the prover cannot read would be no answer.

Two questions, each under the same depth and the same per-question timeout:
1. Target reachability: for each tool a forbid rule restricts, is there one allowed call within
   the depth (prove.check.reachable, the search `check` uses for its warn lines)? None is GF303,
   information only: blocking a tool outright is often the point.
2. Effect of each forbid rule F: do the rules and the rules without F decide any session of up
   to the depth differently? This is the semantic diff search of `greenflag diff --prove`
   (policydiff.compare_policies, the rules as OLD and the rules without F as NEW), whose
   witnesses the engine confirms with both rule sets. A difference found means F changes a
   decision: no finding. Equivalence means F changes no decision within the depth. Then a
   second search tells the two reasons apart: F's tool has no allowed call even without F
   (GF302, the rule can never fire) or it does and the other rules already deny everything F
   would (GF301, a redundant restriction).

A timeout, a question the solver refuses, or a run the engine does not confirm is listed as not
decided and makes the run exit 2. It is never reported as redundant or unreachable. Every finding
is bounded: it says nothing about sessions longer than the depth or tools outside the model. A
redundant rule may still be worth keeping as documentation; lint reports what the solver found,
not what the rules ought to require.

This module and prove.check are the lint code that imports the solver; prove.lint never does.
"""

from __future__ import annotations

import math

from agent_greenflag.engine.builtin import display_value
from agent_greenflag.prove.check import (
    ASSUMPTION_NOTE,
    DEFAULT_DEPTH,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_DEPTH,
    MIN_DEPTH,
    WINDOW_NOTE,
    Inputs,
    reachable,
)
from agent_greenflag.prove.lint import (
    DeepInfo,
    Diagnostic,
    FastResult,
    PlacedRule,
    Related,
    Report,
    Skipped,
)
from agent_greenflag.prove.policydiff import Overall, compare_policies
from agent_greenflag.prove.solver import Found, NotFound, Unknown
from agent_greenflag.prove.tool_model import ToolModel
from agent_greenflag.rules import CallTest, Effect, Rule

NEVER_CLAIMED_NOTE = (
    "note: a timeout or a question the solver refuses is reported as not decided, never as "
    "redundant or unreachable."
)


def run_deep(result: FastResult, depth_text: str | None, timeout_text: str | None) -> None:
    """Ask the deep questions and add their findings, skips and bounds to result.report."""
    report = result.report
    depth = _depth(depth_text, report)
    timeout_s = _timeout(timeout_text, report)
    if depth is None or timeout_s is None:
        return
    if result.tools is None:
        report.skipped.append(Skipped("deep", "no tool model loaded", incomplete=True))
        return
    if not result.rules_clean:
        report.skipped.append(
            Skipped(
                "deep",
                "the rules have errors above; fix them so the solver can read the rules",
                incomplete=True,
            )
        )
        return
    asker = _Asker(result.tools, depth, timeout_s)
    rules = [item.rule for item in result.rules]
    forbids = [item for item in result.rules if item.rule.effect is Effect.FORBID]
    for tool in dict.fromkeys(item.rule.tool for item in forbids):
        on_tool = [item for item in forbids if item.rule.tool == tool]
        _target(asker, rules, tool, on_tool, report)
    for item in forbids:
        _effect(asker, rules, item, report)
    report.deep = DeepInfo(depth, timeout_s, _assumptions(rules, depth), asker.questions)


class _Asker:
    """Puts the solver questions and counts them."""

    def __init__(self, tools: ToolModel, depth: int, timeout_s: float) -> None:
        self.tools = tools
        self.depth = depth
        self.timeout_s = timeout_s
        self.questions = 0

    def reachable(self, rules: list[Rule], tool: str) -> Found | NotFound | Unknown:
        self.questions += 1
        return reachable(Inputs(tuple(rules), self.tools, ()), tool, self.depth, self.timeout_s)

    def changes_decision(self, rules: list[Rule], others: list[Rule]) -> bool | Unknown:
        """True when some session of up to the depth is decided differently without the rule.

        False only when both directions of the comparison found no difference. Anything left
        undecided (a timeout, a refused input, an unconfirmed witness) is Unknown.
        """
        self.questions += 1
        compared = compare_policies(
            rules, others, self.tools, depth=self.depth, timeout_s=self.timeout_s
        )
        overall = compared.overall
        if overall is Overall.EQUIVALENT:
            return False
        if overall is Overall.INCOMPLETE:
            found = any(result.witness is not None for result in compared.results)
            if found:
                return True
            reasons = [result.reason for result in compared.results if result.reason]
            return Unknown(reasons[0] if reasons else "the comparison did not finish")
        return True


def _target(
    asker: _Asker, rules: list[Rule], tool: str, on_tool: list[PlacedRule], report: Report
) -> None:
    first = on_tool[0]
    match asker.reachable(rules, tool):
        case Found():
            return
        case NotFound():
            report.diagnostics.append(
                _diag(
                    "GF303",
                    first,
                    f"tool {tool!r} has no allowed call within depth {asker.depth}: the rules on "
                    "it deny every call the model allows",
                    "if the tool should be usable, find the rule that denies every call to it",
                    about_rule=False,
                    related=tuple(_related(item) for item in on_tool),
                )
            )
        case Unknown() as unknown:
            report.skipped.append(
                Skipped(
                    "deep.reachability",
                    _reason(unknown),
                    subject=f"tool {display_value(tool)}",
                    incomplete=True,
                )
            )


def _effect(asker: _Asker, rules: list[Rule], item: PlacedRule, report: Report) -> None:
    rule = item.rule
    others = [other for other in rules if other is not rule]
    outcome = asker.changes_decision(rules, others)
    if outcome is True:
        return
    if isinstance(outcome, Unknown):
        _not_decided(item, outcome, report)
        return
    match asker.reachable(others, rule.tool):
        case NotFound():
            report.diagnostics.append(
                _diag(
                    "GF302",
                    item,
                    f"never fires within depth {asker.depth}: even without this rule, tool "
                    f"{rule.tool!r} has no allowed call",
                    f"check the other rules on {rule.tool!r}; if blocking it outright is "
                    "intended, this rule can go",
                )
            )
        case Found():
            report.diagnostics.append(
                _diag(
                    "GF301",
                    item,
                    f"adds no restriction within depth {asker.depth}: every {rule.tool!r} call "
                    "it denies is already denied by the other rules",
                    "delete it, or change it to the restriction you meant. This finding is about "
                    "removing this one rule: two rules that cover each other are each reported, "
                    "so delete one and run lint --deep again",
                )
            )
        case Unknown() as unknown:
            _not_decided(item, unknown, report)


def _not_decided(item: PlacedRule, unknown: Unknown, report: Report) -> None:
    report.skipped.append(
        Skipped(
            "deep.redundancy",
            _reason(unknown),
            path=str(item.path),
            subject=f"rule {display_value(item.rule.rule_id)}",
            incomplete=True,
        )
    )


def _reason(unknown: Unknown) -> str:
    if unknown.reason == "timeout":
        return "timed out; raise --timeout or lower --depth"
    return unknown.reason


def _diag(
    code: str,
    item: PlacedRule,
    message: str,
    fix: str,
    *,
    about_rule: bool = True,
    related: tuple[Related, ...] = (),
) -> Diagnostic:
    """A finding at item's line. `about_rule` False leaves the rule id out (a tool finding)."""
    return Diagnostic(
        code,
        str(item.path),
        item.rule.line,
        message,
        fix,
        rule_id=item.rule.rule_id if about_rule else None,
        tool=item.rule.tool,
        related=related,
    )


def _related(item: PlacedRule) -> Related:
    return Related(str(item.path), item.rule.line, item.rule.rule_id)


def _assumptions(rules: list[Rule], depth: int) -> tuple[str, ...]:
    notes = [
        f"note: findings hold only for sessions of at most {depth} calls under the tools.yaml "
        "model; unmodeled tools are invisible.",
        ASSUMPTION_NOTE,
    ]
    windowed = any(
        not isinstance(condition, CallTest) and condition.window is not None
        for rule in rules
        for condition in rule.conditions
    )
    if windowed:
        notes.append(WINDOW_NOTE)
    notes.append(NEVER_CLAIMED_NOTE)
    return tuple(notes)


def _depth(text: str | None, report: Report) -> int | None:
    if text is None:
        return DEFAULT_DEPTH
    try:
        depth = int(text)
    except ValueError:
        depth = MIN_DEPTH - 1
    if MIN_DEPTH <= depth <= MAX_DEPTH:
        return depth
    report.config_errors.append(
        f"depth must be {MIN_DEPTH} to {MAX_DEPTH}, got {display_value(text)}"
    )
    return None


def _timeout(text: str | None, report: Report) -> float | None:
    if text is None:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        seconds = float(text)
    except ValueError:
        seconds = math.nan
    if math.isfinite(seconds) and seconds > 0:
        return seconds
    report.config_errors.append(
        f"timeout must be a positive number of seconds, got {display_value(text)}"
    )
    return None
