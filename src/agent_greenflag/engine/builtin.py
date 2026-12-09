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

Denial reasons:
- A rule with a `say` template gives "Denied by <rule-id>: <filled template>". Placeholders are
  `{call.<arg>}` and `{seen.<arg>}` (see rules.py). A value that is missing, not a string,
  number or bool, or empty renders as "?".
- Values come from untrusted call and history data. Control and bidi characters become spaces,
  whitespace runs collapse, and each value is cut to MAX_VALUE_CHARS. Rendering never raises.
- A rule with no `say` keeps the generic "denied by rule <ids>" wording. Plain rules are grouped
  into one such phrase, and each `say` reason is joined with a space.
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

_EQUALITY_OPS: frozenset[Op] = frozenset({Op.EQ, Op.NE})
MAX_VALUE_CHARS = 120
_PLACEHOLDER = re.compile(r"\{(call|seen)\.([\w\-]+)\}")
# Unicode categories that can hide or reshape text: controls, format (bidi, zero-width, soft
# hyphen, tags), line and paragraph separators, and private use.
_UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Co", "Cs"})
# Variation selectors and the variation selector supplement are category Mn, so list them.
_UNSAFE_CODEPOINTS = ((0xFE00, 0xFE0F), (0xE0000, 0xE007F), (0xE0100, 0xE01EF))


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

    def evaluate(self, history: Sequence[Event], call: Call) -> Verdict:
        executed = tuple(event for event in history if event.verdict.allowed)
        fired = tuple(
            rule
            for rule in self._forbids
            if rule.tool == call.tool and _fires(rule.conditions, executed, call)
        )
        if fired:
            rule_ids = tuple(rule.rule_id for rule in fired)
            reason = _deny_reason(fired, executed, call)
            return Verdict(allowed=False, rule_ids=rule_ids, reason=reason)
        return Verdict(allowed=True, rule_ids=(), reason="allowed: no forbid rule fired")


def _deny_reason(fired: Sequence[Rule], executed: Sequence[Event], call: Call) -> str:
    parts = [
        f"Denied by {rule.rule_id}: {_render(rule.say, call, _witness(rule, executed, call))}"
        for rule in fired
        if rule.say is not None
    ]
    plain_ids = [rule.rule_id for rule in fired if rule.say is None]
    if plain_ids:
        parts.append("denied by rule " + ", ".join(plain_ids))
    return " ".join(parts)


def _witness(rule: Rule, executed: Sequence[Event], call: Call) -> Event | None:
    """The earliest earlier event that satisfied the rule's first positive `seen` condition."""
    for condition in rule.conditions:
        if isinstance(condition, Seen) and condition.expected:
            matches = _matching(condition.tool, condition.tests, executed, call)
            if matches:
                return matches[0]
    return None


def _render(template: str, call: Call, witness: Event | None) -> str:
    """Fill {call.<arg>} and {seen.<arg>}. Total: a missing value renders as '?'."""

    def fill(match: re.Match[str]) -> str:
        source, name = match.group(1), match.group(2)
        if source == "call":
            return display_value(call.args.get(name))
        return display_value(None if witness is None else witness.call.args.get(name))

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


def _fires(conditions: Sequence[Condition], executed: Sequence[Event], call: Call) -> bool:
    return all(_holds(condition, executed, call) is not _Truth.FALSE for condition in conditions)


def _holds(condition: Condition, executed: Sequence[Event], call: Call) -> _Truth:
    match condition:
        case Seen(tool=tool, tests=tests, expected=expected):
            return _truth(bool(_matching(tool, tests, executed, call)) == expected)
        case Count(tool=tool, tests=tests, op=op, bound=bound):
            return _compare(len(_matching(tool, tests, executed, call)), op, bound)
        case Sum():
            return _sum_holds(condition, executed, call)
        case CallTest(name=name, op=op, value=value):
            return _compare(call.args.get(name), op, _operand(value, call))
    assert_never(condition)


def _sum_holds(condition: Sum, executed: Sequence[Event], call: Call) -> _Truth:
    total: int | float = 0
    for event in _matching(condition.tool, condition.tests, executed, call):
        amount = _number(event.call.args.get(condition.field))
        if amount is None:
            return _Truth.INDETERMINATE
        total += amount
    if condition.plus_call is not None:
        extra = _number(call.args.get(condition.plus_call))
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


def _field_test_holds(test: FieldTest, event: Event, call: Call) -> bool:
    """Where-clause tests are strict: anything other than TRUE filters the event out."""
    return _compare(_field_value(test.field, event), test.op, _operand(test.value, call)) is (
        _Truth.TRUE
    )


def _field_value(field: Field, event: Event) -> object:
    if field.source == "arg":
        return event.call.args.get(field.name)
    result = event.result
    if isinstance(result, Mapping):
        value: object = result.get(field.name)
        return value
    return None


def _operand(value: Scalar | CallRef, call: Call) -> object:
    if isinstance(value, CallRef):
        return call.args.get(value.name)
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
