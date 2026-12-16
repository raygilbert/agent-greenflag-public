"""Mine candidate rules from sessions. Pure: core imports only, no prover, no files.

Two miners, both over allowed events, evidence from normal sessions only, forbid rules only.
The precedes miner looks for "tool A comes before tool B", optionally joined on an equal
argument (`unseen A where arg.service == call.service`), and proposes it only when every normal
session with B follows it, enough of them do, and an incident session breaks it. The count-cap
miner looks for "at most N calls of T per session" (per join value when joined) and proposes it
only when an incident session goes past the most any normal session did. A pattern nobody
breaks (draft_note before post_note) is a habit, not a rule.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, NamedTuple

from agent_greenflag.model import Event
from agent_greenflag.rules import (
    CallRef,
    Condition,
    Count,
    Effect,
    Field,
    FieldTest,
    Op,
    RuleSyntaxError,
    Seen,
    parse_rules,
)

CandidateKind = Literal["precedes", "count"]

MIN_SUPPORTING_SESSIONS = 5
OPENER_SHARE = 0.9
MAX_EXAMPLES = 3
MAX_JOIN_ARGS = 20  # join arguments tried per target tool (per tool pair for precedes), sorted

_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


class UnsafeNameError(ValueError):
    """A tool or argument name that may not go into rule text."""


class RuleText(NamedTuple):
    """The pieces of one precedes rule: its id, the condition text and the full rule line."""

    rule_id: str
    condition: str
    text: str


@dataclass(frozen=True, slots=True)
class Candidate:
    """One proposed rule with the evidence behind it. Not yet verified."""

    kind: CandidateKind
    tool: str
    condition: str
    rule_id: str
    rule: str
    required_tool: str | None  # precedes: the tool that must come first; count: None
    join_arg: str | None
    sessions_with_target: int
    supporting: int
    contradicting: int
    examples: tuple[str, ...]
    ceiling: int | None = None  # count candidates: the most calls a normal session made


def _check_names(*names: str | None) -> None:
    for name in names:
        if name is not None and not _NAME.fullmatch(name):
            raise UnsafeNameError("name is not a plain identifier")


def _finish(kind: str, tool: str, condition: str, reason: str) -> RuleText:
    """Put the pieces together; the id is `learned-<kind>-` plus 8 hex digits of the body hash."""
    body = f'on {tool} when {condition} say "{reason}"'
    rule_id = f"learned-{kind}-{hashlib.sha256(body.encode()).hexdigest()[:8]}"
    return RuleText(rule_id, condition, f"forbid {rule_id} {body}")


def _parses_to(rule: RuleText, tool: str, condition: Condition) -> bool:
    try:
        rules = parse_rules(rule.text)
    except RuleSyntaxError:
        return False
    if len(rules) != 1:
        return False
    parsed = rules[0]
    return (
        parsed.rule_id == rule.rule_id
        and parsed.effect is Effect.FORBID
        and parsed.tool == tool
        and parsed.conditions == (condition,)
    )


def _join_tests(join: str | None) -> tuple[FieldTest, ...]:
    return () if join is None else (FieldTest(Field("arg", join), Op.EQ, CallRef(join)),)


def build_precedes_rule(tool: str, required_tool: str, join_arg: str | None) -> RuleText:
    """Build the rule that forbids `tool` unless `required_tool` was seen (matching on join_arg).

    Raises UnsafeNameError for any name outside letters, digits, underscore and hyphen, so no
    quote or line break can reach the rule text.
    """
    _check_names(tool, required_tool, join_arg)
    if join_arg is None:
        condition = f"unseen {required_tool}"
        reason = f"{required_tool} has not been seen in this session. Run it before {tool}."
    else:
        condition = f"unseen {required_tool} where arg.{join_arg} == call.{join_arg}"
        reason = (
            f"no {required_tool} for {{call.{join_arg}}} yet. "
            f"Run it for {{call.{join_arg}}} before {tool}."
        )
    return _finish("precedes", tool, condition, reason)


def _parses_back(rule: RuleText, tool: str, required_tool: str, join: str | None) -> bool:
    return _parses_to(rule, tool, Seen(required_tool, _join_tests(join), False))


# A join value as the engine compares it: numbers with numbers, str with str, bool with bool.
# Anything else (lists, dicts, None, NaN, bool against int) never equals, so `unseen` fires.
# Mirrors BuiltinEngine._compare; tests/test_mine_precedes.py checks the two agree.
_JoinKey = tuple[str, object]


def _join_key(value: object) -> _JoinKey | None:
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, float):
        return ("number", value) if math.isfinite(value) else None
    if isinstance(value, int):
        return ("number", value)
    if isinstance(value, str):
        return ("str", value)
    return None


class _SessionIndex:
    """One session's allowed events, indexed so a pattern check is linear in the target calls.

    Only the argument names in `wanted` (per tool) are indexed: those are the only joins a
    miner tries, and a call can carry far more arguments than that (MAX_JOIN_ARGS)."""

    def __init__(self, session: Sequence[Event], wanted: Mapping[str, Collection[str]]) -> None:
        self.session_id = session[0].session
        self.positions: dict[str, list[int]] = {}
        self.first_by_tool: dict[str, int] = {}
        self.first_by_value: dict[tuple[str, str, _JoinKey], int] = {}
        self.args: list[Mapping[str, object]] = []
        self.peak: dict[tuple[str, str | None], int] = {}
        counts: Counter[tuple[str, str, _JoinKey]] = Counter()
        for index, event in enumerate(session):
            tool = event.call.tool
            self.args.append(event.call.args)
            self.positions.setdefault(tool, []).append(index)
            self.first_by_tool.setdefault(tool, index)
            args = event.call.args
            for name in wanted.get(tool, ()):
                if name not in args:
                    continue
                key = _join_key(args[name])
                if key is not None:
                    self.first_by_value.setdefault((tool, name, key), index)
                    counts[(tool, name, key)] += 1
        for tool, found in self.positions.items():
            self.peak[(tool, None)] = len(found)
        for (tool, name, _), number in counts.items():
            self.peak[(tool, name)] = max(self.peak.get((tool, name), 0), number)

    def has(self, tool: str) -> bool:
        return tool in self.positions

    def most(self, tool: str, join: str | None) -> int:
        """The most calls to `tool` sharing one `join` value (all calls when join is None)."""
        return self.peak.get((tool, join), 0)

    def breaks(self, tool: str, required: str, join: str | None) -> bool:
        """True when some call to `tool` has no earlier `required` call (matching on `join`)."""
        for index in self.positions.get(tool, ()):
            if join is None:
                first = self.first_by_tool.get(required)
            else:
                key = _join_key(self.args[index].get(join))
                first = None if key is None else self.first_by_value.get((required, join, key))
            if first is None or first >= index:
                return True
        return False


def _opens(session: Sequence[Event]) -> str:
    return session[0].call.tool


def _openers(sessions: Sequence[Sequence[Event]]) -> frozenset[str]:
    opening = Counter(_opens(session) for session in sessions)
    return frozenset(
        tool for tool, count in opening.items() if count >= OPENER_SHARE * len(sessions)
    )


def _arg_names(sessions: Sequence[Sequence[Event]]) -> dict[str, set[str]]:
    """Per tool, the argument names with a value a join can compare (others cannot join)."""
    names: dict[str, set[str]] = {}
    for session in sessions:
        for event in session:
            joinable = names.setdefault(event.call.tool, set())
            joinable.update(k for k, v in event.call.args.items() if _join_key(v) is not None)
    return names


def _candidate(
    tool: str,
    required: str,
    join: str | None,
    normal: Sequence[_SessionIndex],
    incident: Sequence[_SessionIndex],
) -> Candidate | None:
    with_target = [s for s in normal if s.has(tool)]
    contradicting = sum(s.breaks(tool, required, join) for s in with_target)
    supporting = len(with_target) - contradicting
    broken_by = sorted(s.session_id for s in incident if s.breaks(tool, required, join))
    if contradicting or supporting < MIN_SUPPORTING_SESSIONS or not broken_by:
        return None
    try:
        rule = build_precedes_rule(tool, required, join)
    except UnsafeNameError:
        return None
    if not _parses_back(rule, tool, required, join):
        return None
    return Candidate(
        kind="precedes",
        tool=tool,
        condition=rule.condition,
        rule_id=rule.rule_id,
        rule=rule.text,
        required_tool=required,
        join_arg=join,
        sessions_with_target=len(with_target),
        supporting=supporting,
        contradicting=contradicting,
        examples=tuple(broken_by[:MAX_EXAMPLES]),
    )


def mine_precedes(
    sessions: Sequence[Sequence[Event]],
    incident_sessions: frozenset[str],
    modeled_tools: Collection[str],
) -> list[Candidate]:
    """Propose "B needs A first" rules, at most one per target tool, sorted by tool.

    Only allowed events count. Normal sessions (not in incident_sessions) give the evidence;
    incident sessions only prove a pattern can be broken. Tools outside modeled_tools and tools
    that open nearly every session are left out.
    """
    cleaned = [
        allowed for allowed in ([e for e in s if e.verdict.allowed] for s in sessions) if allowed
    ]
    openers = _openers(cleaned)
    names = _arg_names(cleaned)
    tools = sorted(set(names) & set(modeled_tools) - openers)
    joins = {
        (tool, required): sorted(names[tool] & names[required])[:MAX_JOIN_ARGS]
        for tool in tools
        for required in tools
        if required != tool
    }
    wanted: dict[str, set[str]] = {}
    for (_, required), tried in joins.items():
        wanted.setdefault(required, set()).update(tried)
    normal = [_SessionIndex(s, wanted) for s in cleaned if s[0].session not in incident_sessions]
    incident = [_SessionIndex(s, wanted) for s in cleaned if s[0].session in incident_sessions]
    found: list[Candidate] = []
    for tool in tools:
        options = (
            candidate
            for required in tools
            if required != tool
            for join in [*joins[(tool, required)], None]
            if (candidate := _candidate(tool, required, join, normal, incident)) is not None
        )
        best = min(
            options,
            key=lambda c: (c.join_arg is None, c.required_tool, c.join_arg or ""),
            default=None,
        )
        if best is not None:
            found.append(best)
    return found


def build_count_rule(tool: str, join_arg: str | None, ceiling: int) -> RuleText:
    """Build the rule that forbids `tool` once `ceiling` earlier calls (sharing join_arg) ran.

    Raises UnsafeNameError for any name outside letters, digits, underscore and hyphen.
    """
    _check_names(tool, join_arg)
    if join_arg is None:
        condition = f"count {tool} >= {ceiling}"
        reason = f"{tool} already ran {ceiling} times in this session. Stop and escalate."
    else:
        condition = f"count {tool} where arg.{join_arg} == call.{join_arg} >= {ceiling}"
        reason = (
            f"{tool} already ran {ceiling} times for {{call.{join_arg}}} in this session. "
            "Stop and escalate."
        )
    return _finish("count", tool, condition, reason)


def _count_parses_back(rule: RuleText, tool: str, join: str | None, ceiling: int) -> bool:
    return _parses_to(rule, tool, Count(tool, _join_tests(join), Op.GE, ceiling))


def _count_candidate(
    tool: str,
    join: str | None,
    normal: Sequence[_SessionIndex],
    incident: Sequence[_SessionIndex],
) -> Candidate | None:
    with_target = [s for s in normal if s.has(tool)]
    if len(with_target) < MIN_SUPPORTING_SESSIONS:
        return None
    ceiling = max(s.most(tool, join) for s in with_target)
    broken_by = sorted(s.session_id for s in incident if s.most(tool, join) > ceiling)
    if ceiling < 1 or not broken_by:
        return None
    try:
        rule = build_count_rule(tool, join, ceiling)
    except UnsafeNameError:
        return None
    if not _count_parses_back(rule, tool, join, ceiling):
        return None
    return Candidate(
        kind="count",
        tool=tool,
        condition=rule.condition,
        rule_id=rule.rule_id,
        rule=rule.text,
        required_tool=None,
        join_arg=join,
        sessions_with_target=len(with_target),
        supporting=len(with_target),
        contradicting=0,
        examples=tuple(broken_by[:MAX_EXAMPLES]),
        ceiling=ceiling,
    )


def mine_count_caps(
    sessions: Sequence[Sequence[Event]],
    incident_sessions: frozenset[str],
    modeled_tools: Collection[str],
) -> list[Candidate]:
    """Propose "at most N calls per session" rules, at most one per tool, sorted by tool.

    N is the most calls (to one join value, when joined) any normal session made. A cap is
    proposed only when an incident session went past it. A joined cap (smallest argument name
    first) wins over a cap on the whole session. Same filters as mine_precedes.
    """
    cleaned = [
        allowed for allowed in ([e for e in s if e.verdict.allowed] for s in sessions) if allowed
    ]
    openers = _openers(cleaned)
    names = _arg_names(cleaned)
    tools = sorted(set(names) & set(modeled_tools) - openers)
    joins = {tool: sorted(names[tool])[:MAX_JOIN_ARGS] for tool in tools}
    normal = [_SessionIndex(s, joins) for s in cleaned if s[0].session not in incident_sessions]
    incident = [_SessionIndex(s, joins) for s in cleaned if s[0].session in incident_sessions]
    found: list[Candidate] = []
    for tool in tools:
        for join in [*joins[tool], None]:
            candidate = _count_candidate(tool, join, normal, incident)
            if candidate is not None:
                found.append(candidate)
                break
    return found
