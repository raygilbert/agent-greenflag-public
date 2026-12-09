"""Verify one mined rule before it is proposed: five steps, the first failure drops it.

1. parse: the rule text is one forbid rule, new id, and names only tools.yaml things.
2. redundancy: the prover looks for a call the current rules allow and the new rule blocks. None
   (`already-enforced`) means the rule adds nothing. A found call must be confirmed by the engine.
3. reachability: with the rule added, some allowed call to its tool still exists.
4. properties: every property in properties.yaml still proves with the rule added.
5. replay: every session is replayed with and without the rule. A normal session (not in
   `incidents`) that only the new rule blocks drops the candidate. Incident sessions are expected
   to be blocked.

Undecided is never a pass: a timeout or an encoding the solver refuses drops the candidate. So does
any unexpected exception (`verify-error`). One timeout is shared by all the prover calls. The rule
text comes from miners, built from validated names, and is parsed back here all the same.

This is the only learn module that imports agent_greenflag.prove (rule 5 in
tests/test_architecture.py).
"""

from __future__ import annotations

import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Protocol

from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.learn.mine import Candidate
from agent_greenflag.model import Event
from agent_greenflag.prove import witness
from agent_greenflag.prove.check import CheckError, Inputs, load_inputs
from agent_greenflag.prove.properties import Property, rule_as_property
from agent_greenflag.prove.solver import Found, NotFound, Unknown, find_violation
from agent_greenflag.prove.tool_model import ReferenceCheckError, ToolModel, check_references
from agent_greenflag.replay import SessionReplay, replay_session
from agent_greenflag.rules import Effect, Rule, RuleSyntaxError, parse_rules, rule_id_key

DEFAULT_DEPTH = 8
DEFAULT_TIMEOUT_SECONDS = 60.0

PROVED = "proved"
FAIL = "fail"
TIMEOUT = "timeout"

VERSION_HEADER = "version-header"
PARSE_ERROR = "parse-error"
NOT_ONE_FORBID_RULE = "not-one-forbid-rule"
DUPLICATE_ID = "duplicate-id"
UNKNOWN_REFERENCE = "unknown-reference"
ALREADY_ENFORCED = "already-enforced"
PROVER_UNCONFIRMED = "prover-unconfirmed"
PROVER_UNKNOWN = "prover-unknown"
TARGET_UNREACHABLE = "target-unreachable"
PROPERTY_FAILS = "property-fails"
CLEAN_SESSION_BLOCKED = "clean-session-blocked"
VERIFY_ERROR = "verify-error"

_REFERENCE_SOURCE = Path("<candidate>")
_PROPERTIES_SOURCE = Path("properties.yaml")


class InputsError(Exception):
    """rules, properties or tools cannot be loaded. The message is the reason, one line."""


def load_verify_inputs(rules: Path, properties: Path, tools: Path) -> Inputs:
    """Load and cross-check the three input files, the way `check` does. Raises InputsError.

    The seam learn.command uses, so only this module imports the prover (architecture rule 5).
    """
    try:
        return load_inputs(rules, properties, tools)
    except CheckError as err:
        raise InputsError(str(err)) from err


class FindViolation(Protocol):
    """The prover seam: solver.find_violation, or a stand-in in tests."""

    def __call__(
        self,
        rules: Sequence[Rule],
        tools: ToolModel,
        prop: Property,
        *,
        depth: int,
        timeout_s: float,
    ) -> Found | NotFound | Unknown: ...


@dataclass(frozen=True, slots=True)
class BlockedSession:
    """A session the new rule blocks and the current rules do not: where it first stops.

    source is the index of the session in the `sessions` argument and position the 1-based place
    of the blocked event in it, so a caller can name the trace line without searching.
    """

    session: str
    seq: int
    source: int
    position: int


@dataclass(frozen=True, slots=True)
class ReplaySummary:
    """sessions replayed, those the new rule blocks (or blocks earlier), and how many were normal.

    normal_newly_blocked counts newly blocked sessions that are not incidents.
    """

    sessions: int
    newly_blocked: tuple[BlockedSession, ...]
    normal_newly_blocked: int


@dataclass(frozen=True, slots=True)
class VerifyResult:
    """The verdict on one rule. `reason` is None when ok, else one of the reason codes above.

    depth is the search depth used. example_block is the prover's call sequence that the new rule
    blocks and the current rules allow (empty if none was found). properties maps each property id
    checked with the rule added to proved, fail or timeout. detail is the exception type name for
    `verify-error`, else empty.
    """

    ok: bool
    reason: str | None
    depth: int
    example_block: tuple[Event, ...]
    target_reachable: bool
    properties: Mapping[str, str]
    replay: ReplaySummary
    detail: str = ""


_NO_REPLAY = ReplaySummary(0, (), 0)


class _Drop(Exception):
    """A step failed: the candidate is dropped with this reason code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(slots=True)
class _Findings:
    example_block: tuple[Event, ...] = ()
    target_reachable: bool = False
    properties: dict[str, str] = field(default_factory=dict)
    replay: ReplaySummary = _NO_REPLAY


@dataclass(frozen=True, slots=True)
class _Budget:
    """The depth and one deadline shared by every prover call of one verification."""

    depth: int
    deadline: float
    find: FindViolation

    def search(
        self, rules: Sequence[Rule], tools: ToolModel, prop: Property
    ) -> Found | NotFound | Unknown:
        remaining = max(0.0, self.deadline - time.monotonic())
        return self.find(rules, tools, prop, depth=self.depth, timeout_s=remaining)


def verify_candidate(
    candidate: Candidate,
    inputs: Inputs,
    sessions: Sequence[Sequence[Event]],
    incidents: frozenset[str] = frozenset(),
    *,
    depth: int = DEFAULT_DEPTH,
    timeout_s: float = DEFAULT_TIMEOUT_SECONDS,
    find: FindViolation = find_violation,
) -> VerifyResult:
    """Verify a mined candidate's rule text. See verify_rule."""
    return verify_rule(
        candidate.rule, inputs, sessions, incidents, depth=depth, timeout_s=timeout_s, find=find
    )


def verify_rule(
    rule_text: str,
    inputs: Inputs,
    sessions: Sequence[Sequence[Event]],
    incidents: frozenset[str] = frozenset(),
    *,
    depth: int = DEFAULT_DEPTH,
    timeout_s: float = DEFAULT_TIMEOUT_SECONDS,
    find: FindViolation = find_violation,
) -> VerifyResult:
    """Run the five steps on rule_text against the current rules. Never raises.

    `sessions` are the recorded traces (each a list of events of one session). `incidents` are the
    session ids a person flagged; the new rule may block those. `find` replaces the prover in
    tests. timeout_s is shared by every prover call; an invalid depth or timeout is `verify-error`.
    """
    findings = _Findings()
    reason: str | None = None
    detail = ""
    try:
        _require_budget(depth, timeout_s)
        budget = _Budget(depth, time.monotonic() + timeout_s, find)
        _run_steps(rule_text, inputs, sessions, incidents, budget, findings)
    except _Drop as drop:
        reason = drop.reason
    except Exception as err:  # fail closed: whatever went wrong, the rule is not proposed
        reason = VERIFY_ERROR
        detail = type(err).__name__
    return VerifyResult(
        ok=reason is None,
        reason=reason,
        depth=depth,
        example_block=findings.example_block,
        target_reachable=findings.target_reachable,
        properties=MappingProxyType(dict(findings.properties)),
        replay=findings.replay,
        detail=detail,
    )


def _require_budget(depth: int, timeout_s: float) -> None:
    if depth < 1:
        raise ValueError(f"depth must be at least 1, got {depth}")
    if not math.isfinite(timeout_s) or timeout_s < 0:
        raise ValueError(f"timeout_s must be finite and not negative, got {timeout_s}")


def _run_steps(
    rule_text: str,
    inputs: Inputs,
    sessions: Sequence[Sequence[Event]],
    incidents: frozenset[str],
    budget: _Budget,
    findings: _Findings,
) -> None:
    rule = _parse(rule_text, inputs)
    prop = rule_as_property(rule)
    _check_redundancy(prop, inputs, budget, findings)
    with_rule = (*inputs.rules, rule)
    _check_reachable(rule, with_rule, inputs.tools, budget, findings)
    _check_properties(with_rule, inputs, budget, findings)
    _check_replay(inputs.rules, with_rule, sessions, incidents, findings)


def _parse(rule_text: str, inputs: Inputs) -> Rule:
    if rule_text.lstrip().startswith("version"):
        raise _Drop(VERSION_HEADER)  # the rule body only: the file header belongs to rules/*.dw
    try:
        rules = parse_rules(rule_text, "<candidate>")
    except RuleSyntaxError as err:
        raise _Drop(PARSE_ERROR) from err
    if len(rules) != 1 or rules[0].effect is not Effect.FORBID:
        raise _Drop(NOT_ONE_FORBID_RULE)
    rule = rules[0]
    if rule_id_key(rule.rule_id) in {rule_id_key(existing.rule_id) for existing in inputs.rules}:
        raise _Drop(DUPLICATE_ID)
    try:
        check_references(inputs.tools, (rule,), (), _REFERENCE_SOURCE, _PROPERTIES_SOURCE)
    except ReferenceCheckError as err:
        raise _Drop(UNKNOWN_REFERENCE) from err
    return rule


def _check_redundancy(prop: Property, inputs: Inputs, budget: _Budget, findings: _Findings) -> None:
    outcome = budget.search(inputs.rules, inputs.tools, prop)
    match outcome:
        case NotFound():
            raise _Drop(ALREADY_ENFORCED)
        case Unknown():
            raise _Drop(PROVER_UNKNOWN)
        case Found():
            if not witness.confirm(inputs.rules, prop, outcome.events):
                raise _Drop(PROVER_UNCONFIRMED)
            findings.example_block = outcome.events


def _check_reachable(
    rule: Rule,
    with_rule: Sequence[Rule],
    tools: ToolModel,
    budget: _Budget,
    findings: _Findings,
) -> None:
    """Some allowed call to the rule's tool must exist: the trivial "never called" must fail."""
    callable_at_all = Property(rule.rule_id, "reachability", rule.tool, (), rule.line)
    match budget.search(with_rule, tools, callable_at_all):
        case Found():
            findings.target_reachable = True
        case NotFound():
            raise _Drop(TARGET_UNREACHABLE)
        case Unknown():
            raise _Drop(PROVER_UNKNOWN)


def _check_properties(
    with_rule: Sequence[Rule], inputs: Inputs, budget: _Budget, findings: _Findings
) -> None:
    """Re-prove every property with the rule added. Stops at the first one that does not prove."""
    statuses = findings.properties
    for prop in inputs.properties:
        match budget.search(with_rule, inputs.tools, prop):
            case NotFound():
                statuses[prop.id] = PROVED
            case Found():
                statuses[prop.id] = FAIL
                raise _Drop(PROPERTY_FAILS)
            case Unknown():
                statuses[prop.id] = TIMEOUT
                raise _Drop(PROVER_UNKNOWN)


def _check_replay(
    current: Sequence[Rule],
    with_rule: Sequence[Rule],
    sessions: Sequence[Sequence[Event]],
    incidents: frozenset[str],
    findings: _Findings,
) -> None:
    before_engine = BuiltinEngine(current)
    after_engine = BuiltinEngine(with_rule)
    newly: list[BlockedSession] = []
    replayed = 0
    for source, events in enumerate(sessions):
        if not events:
            continue
        replayed += 1
        name = events[0].session
        before = replay_session(name, events, before_engine)
        after = replay_session(name, events, after_engine)
        blocked = _newly_blocked(before, after, source)
        if blocked is not None:
            newly.append(blocked)
    affected = sum(1 for blocked in newly if blocked.session not in incidents)
    findings.replay = ReplaySummary(replayed, tuple(newly), affected)
    if affected:
        raise _Drop(CLEAN_SESSION_BLOCKED)


def _newly_blocked(
    before: SessionReplay, after: SessionReplay, source: int
) -> BlockedSession | None:
    """Blocked now where it was not, or blocked earlier than the current rules block it."""
    if after.first_block is None:
        return None
    if before.first_block is not None and before.first_block.seq <= after.first_block.seq:
        return None
    first = after.first_block
    return BlockedSession(after.session, first.seq, source, first.position)
