"""Built-in evaluator for the `.dw` subset that agent_greenflag.rules parses.

Semantics:
- Default allow. A `forbid` rule fires when its tool is the call's tool and no condition is
  FALSE. A forbid with no `when` clause fires on every call to its tool.
- Each condition is TRUE, FALSE, or INDETERMINATE. INDETERMINATE means the data could not be
  compared: a type mismatch, a missing field, a non-numeric amount, or `matches` on a non-string.
  A forbid fails closed, so an INDETERMINATE condition still fires the rule. Only a FALSE
  condition lets a rule pass.
- Where clauses on look-back events (`seen`, `unseen`, `count`, `sum`) filter events. An event
  whose field is missing or of the wrong type does not match the clause. It is simply not
  counted, so `unseen terms_response where result.order == call.order` still fires when no
  accepted terms exist for that order.
- Look-back conditions range over executed events only: earlier events whose verdict allowed
  the call. A denied call never ran, so it cannot have produced a terms response or a read.
- `sum` fails closed: a non-numeric or missing amount in the call or in any matching earlier
  event makes the condition INDETERMINATE. NaN and infinity count as non-numeric, so they
  fail closed too.
- `not matches` negates `matches`: TRUE and FALSE swap, INDETERMINATE stays INDETERMINATE.
- `matches` uses fnmatchcase with no length cap on the input. Pattern length is capped at parse
  time (rules.MAX_PATTERN_CHARS), because the pattern is author-written.
- `permit` rules are parsed but have no effect in v1. Only `forbid` rules deny. To loosen a
  rule, edit or remove its forbid.

Time windows (`within N`, version 2 rules):
- A windowed look-back keeps only the matching earlier events whose time is at most N seconds
  before `now`, inclusive: `now - ts <= N`. Times are whole seconds (timestamps.epoch_seconds).
- When `now` is missing or unreadable, or any matching earlier event has a missing, unreadable
  or future timestamp, the window cannot be known, so the condition is INDETERMINATE and the
  forbid fires. The denial reason then says the time window could not be checked, and why.
- A condition without `within` ignores time entirely, as in version 1.

Nested arguments: a name with dots, such as `arg.details.kind` or `call.details.kind`, first
looks for that exact key and then walks nested mappings (`details`, then `kind`). When both
exist and differ, the value is ambiguous and every comparison on it is INDETERMINATE. The same
lookup serves `result.<name>`, `call.<name>` and the `{call.<name>}` placeholders.

Denial reasons:
- A rule with a `say` template gives "Denied by <rule-id>: <filled template>". Placeholders are
  `{call.<arg>}` and `{seen.<arg>}` (see rules.py). A value that is missing, not a string,
  number or bool, or empty renders as "?".
- Values come from untrusted call and history data. Control and bidi characters become spaces,
  whitespace runs collapse, and each value is cut to MAX_VALUE_CHARS. Rendering never raises.
- A rule with no `say` keeps the generic "denied by rule <ids>" wording. Plain rules are grouped
  into one such phrase, and each `say` reason is joined with a space.
- When a rule fired only because a `call.<name>` test or a `sum` could not be compared, the
  reason ends with "(could not be checked: ...)" naming the argument, such as "call.comand is
  missing". A misspelled argument name otherwise reads as an ordinary denial on every call.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from enum import Enum
from fnmatch import fnmatchcase
from typing import assert_never

from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.rules import (
    CallRef,
    CallTest,
    Condition,
    Count,
    Effect,
    Field,
    FieldTest,
    Op,
    Rule,
    Scalar,
    Seen,
    Sum,
)
from agent_greenflag.timestamps import epoch_seconds

_EQUALITY_OPS: frozenset[Op] = frozenset({Op.EQ, Op.NE})
MAX_VALUE_CHARS = 120
_PLACEHOLDER = re.compile(r"\{(call|seen)\.([\w.\-]+)\}")
# Unicode categories that can hide or reshape text: controls, format (bidi, zero-width, soft
# hyphen, tags), line and paragraph separators, and private use.
_UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Co", "Cs"})
# Variation selectors and the variation selector supplement are category Mn, so list them.
_UNSAFE_CODEPOINTS = ((0xFE00, 0xFE0F), (0xE0000, 0xE007F), (0xE0100, 0xE01EF))


class _Ambiguous:
    """A dotted name that reads one value as a flat key and another through nested mappings."""

    def __repr__(self) -> str:
        return "<ambiguous>"


AMBIGUOUS = _Ambiguous()
_ABSENT = object()


def lookup(values: Mapping[str, object], name: str) -> object:
    """The value of `name` in values, walking nested mappings for a dotted name.

    An exact key wins when no nested path exists, and the nested path wins when no exact key
    exists. When both exist and differ, the result is AMBIGUOUS, which no comparison accepts.
    A name that is not found gives None, like a missing argument.
    """
    direct = values.get(name, _ABSENT) if name in values else _ABSENT
    if "." not in name:
        return None if direct is _ABSENT else direct
    nested: object = values
    for part in name.split("."):
        if not isinstance(nested, Mapping) or part not in nested:
            nested = _ABSENT
            break
        nested = nested[part]
    if direct is _ABSENT:
        return None if nested is _ABSENT else nested
    if nested is _ABSENT or nested is direct:
        return direct
    if type(nested) is type(direct) and nested == direct:
        return direct
    return AMBIGUOUS


class _Truth(Enum):
    TRUE = "true"
    FALSE = "false"
    INDETERMINATE = "indeterminate"


def _truth(flag: bool) -> _Truth:
    return _Truth.TRUE if flag else _Truth.FALSE


class BuiltinEngine:
    """Evaluates parsed rules over a session's history. Holds no state between calls."""

    def __init__(self, rules: Sequence[Rule]) -> None:
        self._forbids: tuple[Rule, ...] = tuple(
            rule for rule in rules if rule.effect is Effect.FORBID
        )

    def evaluate(self, history: Sequence[Event], call: Call, *, now: str | None = None) -> Verdict:
        executed = tuple(event for event in history if event.verdict.allowed)
        clock = _Clock(now)
        fired = tuple(
            rule
            for rule in self._forbids
            if rule.tool == call.tool and _fires(rule.conditions, executed, call, clock)
        )
        if fired:
            rule_ids = tuple(rule.rule_id for rule in fired)
            reason = _deny_reason(fired, executed, call, clock)
            return Verdict(allowed=False, rule_ids=rule_ids, reason=reason)
        return Verdict(allowed=True, rule_ids=(), reason="allowed: no forbid rule fired")


class _Clock:
    """`now` as given and as whole seconds (None when missing or unreadable)."""

    def __init__(self, now: str | None) -> None:
        self.given = now
        self.seconds = None if now is None else epoch_seconds(now)

    def problem(self) -> str | None:
        if self.given is None:
            return "the clock could not be read"
        if self.seconds is None:
            return "this call has no usable timestamp"
        return None


_EVENT_TIME_PROBLEM = "an earlier event has a missing, unreadable or future timestamp"


def _in_window(window: int | None, events: list[Event], clock: _Clock) -> list[Event] | None:
    """The events inside the window, or None when the window cannot be known."""
    if window is None:
        return events
    now = clock.seconds
    if now is None:
        return None
    kept: list[Event] = []
    for event in events:
        then = epoch_seconds(event.ts)
        if then is None or then > now:
            return None
        if now - then <= window:
            kept.append(event)
    return kept


def _window_problem(rule: Rule, executed: Sequence[Event], call: Call, clock: _Clock) -> str | None:
    """Why a windowed condition of rule could not be decided, or None when every one could."""
    for condition in rule.conditions:
        if isinstance(condition, CallTest) or condition.window is None:
            continue
        clock_problem = clock.problem()
        if clock_problem is not None:
            return clock_problem
        matches = _matching(condition.tool, condition.tests, executed, call)
        if _in_window(condition.window, matches, clock) is None:
            return _EVENT_TIME_PROBLEM
    return None


def _deny_reason(
    fired: Sequence[Rule], executed: Sequence[Event], call: Call, clock: _Clock
) -> str:
    parts = [
        f"Denied by {rule.rule_id}: "
        f"{_render(rule.say, call, _witness(rule, executed, call, clock))}"
        for rule in fired
        if rule.say is not None
    ]
    plain_ids = [rule.rule_id for rule in fired if rule.say is None]
    if plain_ids:
        parts.append("denied by rule " + ", ".join(plain_ids))
    problems = {
        problem
        for rule in fired
        if (problem := _window_problem(rule, executed, call, clock)) is not None
    }
    if problems:
        parts.append(f"(time window could not be checked: {'; '.join(sorted(problems))})")
    unreadable = sorted(
        {
            problem
            for rule in fired
            for condition in rule.conditions
            if (problem := _data_problem(condition, executed, call, clock)) is not None
        }
    )
    if unreadable:
        parts.append(f"(could not be checked: {'; '.join(unreadable)})")
    return " ".join(parts)


def _data_problem(
    condition: Condition, executed: Sequence[Event], call: Call, clock: _Clock
) -> str | None:
    """Why a call test or a sum was INDETERMINATE for a reason other than time, or None."""
    if _holds(condition, executed, call, clock) is not _Truth.INDETERMINATE:
        return None
    if isinstance(condition, CallTest):
        names = [condition.name]
        if isinstance(condition.value, CallRef):
            names.append(condition.value.name)
        for name in names:
            problem = _call_value_problem(name, call)
            if problem is not None:
                return problem
        return f"call.{condition.name} cannot be compared with {condition.op.value}"
    if not isinstance(condition, Sum):
        return None
    matches = _matching(condition.tool, condition.tests, executed, call)
    if _in_window(condition.window, matches, clock) is None:
        return None  # already reported as a time window problem
    extra = condition.plus_call
    if extra is not None and _number(lookup(call.args, extra)) is None:
        return f"call.{extra} is missing or not a number"
    return f"an earlier {condition.tool}.{condition.field} is missing or not a number"


def _call_value_problem(name: str, call: Call) -> str | None:
    value = lookup(call.args, name)
    if value is None:
        return f"call.{name} is missing"
    if value is AMBIGUOUS:
        return f"call.{name} is ambiguous"
    return None


def _witness(rule: Rule, executed: Sequence[Event], call: Call, clock: _Clock) -> Event | None:
    """The earliest earlier event that satisfied the rule's first positive `seen` condition."""
    for condition in rule.conditions:
        if isinstance(condition, Seen) and condition.expected:
            matches = _matching(condition.tool, condition.tests, executed, call)
            matches = _in_window(condition.window, matches, clock) or []
            if matches:
                return matches[0]
    return None


def _render(template: str, call: Call, witness: Event | None) -> str:
    """Fill {call.<arg>} and {seen.<arg>}. Total: a missing value renders as '?'."""

    def fill(match: re.Match[str]) -> str:
        source, name = match.group(1), match.group(2)
        if source == "call":
            return display_value(lookup(call.args, name))
        return display_value(None if witness is None else lookup(witness.call.args, name))

    return _PLACEHOLDER.sub(fill, template)


def is_unsafe_char(char: str) -> bool:
    if unicodedata.category(char) in _UNSAFE_CATEGORIES:
        return True
    return any(low <= ord(char) <= high for low, high in _UNSAFE_CODEPOINTS)


def display_value(value: object) -> str:
    if not isinstance(value, str | int | float | bool):
        return "?"
    try:
        raw = str(value)
    except ValueError:  # int string conversion limit on huge integers
        return "?"
    text = clean_text(raw)[:MAX_VALUE_CHARS]
    return text or "?"


def clean_text(raw: str) -> str:
    """Replace control, format, and bidi characters with spaces and collapse whitespace. No cap."""
    cleaned = "".join(" " if is_unsafe_char(char) else char for char in raw)
    return " ".join(cleaned.split())


def args_json(args: Mapping[str, object]) -> str:
    """A call's arguments as one line of safe JSON for display, or `?` if they cannot be encoded."""
    # ensure_ascii escapes every non-ASCII and control character, so the JSON text is safe to show.
    try:
        text = json.dumps(dict(args), ensure_ascii=True, sort_keys=True)
    except (TypeError, ValueError):
        return "?"
    return display_value(text)


def _fires(
    conditions: Sequence[Condition], executed: Sequence[Event], call: Call, clock: _Clock
) -> bool:
    return all(
        _holds(condition, executed, call, clock) is not _Truth.FALSE for condition in conditions
    )


def _holds(condition: Condition, executed: Sequence[Event], call: Call, clock: _Clock) -> _Truth:
    if isinstance(condition, CallTest):
        return _compare(
            lookup(call.args, condition.name), condition.op, _operand(condition.value, call)
        )
    matches = _in_window(
        condition.window, _matching(condition.tool, condition.tests, executed, call), clock
    )
    if matches is None:
        return _Truth.INDETERMINATE
    match condition:
        case Seen(expected=expected):
            if not expected:
                matches = [event for event in matches if event.validation != "invalid"]
            return _truth(bool(matches) == expected)
        case Count(op=op, bound=bound):
            return _compare(len(matches), op, bound)
        case Sum():
            return _sum_holds(condition, matches, call)
    assert_never(condition)


def _sum_holds(condition: Sum, matches: Sequence[Event], call: Call) -> _Truth:
    total: int | float = 0
    for event in matches:
        amount = _number(event.call.args.get(condition.field))
        if amount is None:
            return _Truth.INDETERMINATE
        total += amount
    if condition.plus_call is not None:
        extra = _number(lookup(call.args, condition.plus_call))
        if extra is None:
            return _Truth.INDETERMINATE
        total += extra
    return _compare(total, condition.op, condition.bound)


def _matching(
    tool: str, tests: Sequence[FieldTest], executed: Sequence[Event], call: Call
) -> list[Event]:
    return [
        event
        for event in executed
        if event.call.tool == tool and all(_field_test_holds(t, event, call) for t in tests)
    ]


def fact_holds(test: FieldTest, call: Call, result: object) -> bool:
    """Use the engine's comparison and lookup semantics for a parsed result fact."""
    if not isinstance(result, Mapping):
        return False
    value = lookup(result, test.field.name)
    return _compare(value, test.op, _operand(test.value, call)) is _Truth.TRUE


def _field_test_holds(test: FieldTest, event: Event, call: Call) -> bool:
    """Where-clause tests are strict: anything other than TRUE filters the event out."""
    return _compare(_field_value(test.field, event), test.op, _operand(test.value, call)) is (
        _Truth.TRUE
    )


def _field_value(field: Field, event: Event) -> object:
    if field.source != "arg" and event.validation == "invalid":
        return None
    if field.source == "outcome":
        return event.outcome if field.name == "status" else event.completed
    if field.source == "arg":
        return lookup(event.call.args, field.name)
    result = event.result
    if isinstance(result, Mapping):
        return lookup(result, field.name)
    return None


def _operand(value: Scalar | CallRef, call: Call) -> object:
    if isinstance(value, CallRef):
        return lookup(call.args, value.name)
    return value


def _number(value: object) -> int | float | None:
    """A finite number, or None. NaN and infinity are not numbers here: NaN compares false to
    everything, so letting it through would let a `>` bound pass silently."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _compare(left: object, op: Op, right: object) -> _Truth:
    """Apply op to two values. Anything the rule language does not define is INDETERMINATE."""
    if op is Op.MATCHES:
        return _glob(left, right)
    if op is Op.NOT_MATCHES:
        return _negate(_glob(left, right))
    left_number = _number(left)
    right_number = _number(right)
    if left_number is not None and right_number is not None:
        return _truth(_ordered(op, left_number, right_number))
    same_plain_kind = type(left) is type(right) and isinstance(left, str | bool)
    if same_plain_kind and op in _EQUALITY_OPS:
        return _truth((left == right) is (op is Op.EQ))
    return _Truth.INDETERMINATE


_KIND_SAMPLES: dict[str, object] = {"string": "a", "integer": 1, "number": 1.5, "boolean": True}


def comparable(left_kind: str, op: Op, right_kind: str) -> bool:
    """True when the engine can decide `left op right` for values of these kinds.

    Kinds are string, integer, number or boolean. False means every such comparison is
    INDETERMINATE here, so a fact built on it could never hold. Asked of _compare itself, so the
    answer cannot drift from the evaluator.
    """
    left = _KIND_SAMPLES[left_kind]
    right = _KIND_SAMPLES[right_kind]
    return _compare(left, op, right) is not _Truth.INDETERMINATE


def _ordered(op: Op, left: int | float, right: int | float) -> bool:
    match op:
        case Op.EQ:
            return left == right
        case Op.NE:
            return left != right
        case Op.LT:
            return left < right
        case Op.LE:
            return left <= right
        case Op.GT:
            return left > right
        case Op.GE:
            return left >= right
        case Op.MATCHES | Op.NOT_MATCHES:
            return False


def _negate(truth: _Truth) -> _Truth:
    """Flip TRUE and FALSE. INDETERMINATE stays INDETERMINATE, so a forbid still fires."""
    match truth:
        case _Truth.TRUE:
            return _Truth.FALSE
        case _Truth.FALSE:
            return _Truth.TRUE
        case _Truth.INDETERMINATE:
            return _Truth.INDETERMINATE


def _glob(text: object, pattern: object) -> _Truth:
    if not isinstance(text, str) or not isinstance(pattern, str):
        return _Truth.INDETERMINATE
    return _truth(fnmatchcase(text, pattern))
