"""An independent reference evaluator for the `.dw` rule subset.

Written for the evals from the written rule semantics and the engine's documented rules, not
copied from agent_greenflag.engine.builtin, so that the engine, the Z3 encoding and this oracle are
three separate implementations. A bug has to be made the same way in two of them to hide.

Semantics, restated: default allow. Only forbid rules matter. A forbid on the call's tool fires
unless some condition is definitely false; a condition that cannot be decided (a type mismatch,
a missing value, a pattern on a non-string) leaves the rule firing. Look-back conditions see only
earlier calls that were allowed. A where test keeps an earlier call only when it is definitely
true. A sum that meets a value that is not a finite number cannot be decided.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from fnmatch import fnmatchcase

from agent_greenflag.model import Call, Event
from agent_greenflag.rules import (
    CallRef,
    CallTest,
    Condition,
    Count,
    Effect,
    FieldTest,
    Op,
    Rule,
    Scalar,
    Seen,
    Sum,
)

# None stands for "cannot be decided".
Truth = bool | None


def _finite_number(value: object) -> float | int | None:
    if type(value) is int:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    return None


def compare(left: object, op: Op, right: object) -> Truth:
    if op in (Op.MATCHES, Op.NOT_MATCHES):
        if type(left) is not str or type(right) is not str:
            return None
        hit = fnmatchcase(left, right)
        return hit if op is Op.MATCHES else not hit
    a, b = _finite_number(left), _finite_number(right)
    if a is not None and b is not None:
        return {
            Op.EQ: a == b,
            Op.NE: a != b,
            Op.LT: a < b,
            Op.LE: a <= b,
            Op.GT: a > b,
            Op.GE: a >= b,
        }[op]
    if op in (Op.EQ, Op.NE) and type(left) is type(right) and type(left) in (str, bool):
        return (left == right) == (op is Op.EQ)
    return None


def _resolve(value: Scalar | CallRef, call: Call) -> object:
    return call.args.get(value.name) if isinstance(value, CallRef) else value


def _field(test: FieldTest, event: Event) -> object:
    if test.field.source == "arg":
        return event.call.args.get(test.field.name)
    if isinstance(event.result, Mapping):
        return event.result.get(test.field.name)
    return None


def _kept(tool: str, tests: Sequence[FieldTest], done: Sequence[Event], call: Call) -> list[Event]:
    return [
        e
        for e in done
        if e.call.tool == tool
        and all(compare(_field(t, e), t.op, _resolve(t.value, call)) is True for t in tests)
    ]


def condition_truth(condition: Condition, done: Sequence[Event], call: Call) -> Truth:
    if isinstance(condition, Seen):
        found = bool(_kept(condition.tool, condition.tests, done, call))
        return found if condition.expected else not found
    if isinstance(condition, Count):
        return compare(
            len(_kept(condition.tool, condition.tests, done, call)), condition.op, condition.bound
        )
    if isinstance(condition, Sum):
        total: float = 0
        for event in _kept(condition.tool, condition.tests, done, call):
            amount = _finite_number(event.call.args.get(condition.field))
            if amount is None:
                return None
            total += amount
        if condition.plus_call is not None:
            extra = _finite_number(call.args.get(condition.plus_call))
            if extra is None:
                return None
            total += extra
        return compare(total, condition.op, condition.bound)
    if isinstance(condition, CallTest):
        return compare(call.args.get(condition.name), condition.op, _resolve(condition.value, call))
    raise TypeError(f"unknown condition {condition!r}")


def fired(rules: Sequence[Rule], history: Sequence[Event], call: Call) -> tuple[str, ...]:
    """The ids of the forbid rules that fire on call, in rule order."""
    done = [e for e in history if e.verdict.allowed]
    return tuple(
        r.rule_id
        for r in rules
        if r.effect is Effect.FORBID
        and r.tool == call.tool
        and all(condition_truth(c, done, call) is not False for c in r.conditions)
    )


def allows(rules: Sequence[Rule], history: Sequence[Event], call: Call) -> bool:
    return not fired(rules, history, call)


def breaks(
    tool: str, conditions: Sequence[Condition], history: Sequence[Event], call: Call
) -> bool:
    """True when an invariant `never: tool when conditions` is broken by call after history."""
    done = [e for e in history if e.verdict.allowed]
    return call.tool == tool and all(
        condition_truth(c, done, call) is not False for c in conditions
    )
