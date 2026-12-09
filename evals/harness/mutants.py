"""Small changes to one rule: the mutants E1 (golden-case strength) and E10 (diff) use."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace

from agent_greenflag.rules import CallTest, Condition, Count, FieldTest, Op, Rule, Seen, Sum

_SWAP = {
    Op.LT: Op.LE,
    Op.LE: Op.LT,
    Op.GT: Op.GE,
    Op.GE: Op.GT,
    Op.EQ: Op.NE,
    Op.NE: Op.EQ,
    Op.MATCHES: Op.NOT_MATCHES,
    Op.NOT_MATCHES: Op.MATCHES,
}


@dataclass(frozen=True)
class Mutant:
    name: str
    rules: tuple[Rule, ...]


def _condition_mutants(c: Condition) -> Iterator[tuple[str, Condition]]:
    if isinstance(c, Seen):
        yield "flip seen/unseen", replace(c, expected=not c.expected)
    if isinstance(c, Count):
        yield f"swap {c.op.value}", replace(c, op=_SWAP[c.op])
        yield "bound +1", replace(c, bound=c.bound + 1)
        yield "bound -1", replace(c, bound=c.bound - 1)
    if isinstance(c, Sum):
        yield f"swap {c.op.value}", replace(c, op=_SWAP[c.op])
        yield "bound +1", replace(c, bound=c.bound + 1)
        yield "bound -1", replace(c, bound=c.bound - 1)
    if isinstance(c, Sum) and c.plus_call is not None:
        yield "drop + call", replace(c, plus_call=None)
    if isinstance(c, CallTest):
        yield f"swap {c.op.value}", replace(c, op=_SWAP[c.op])
        if isinstance(c.value, int | float) and not isinstance(c.value, bool):
            yield "value +1", replace(c, value=c.value + 1)
    if isinstance(c, Seen | Count | Sum):
        for i, test in enumerate(c.tests):
            rest = c.tests[:i] + c.tests[i + 1 :]
            yield f"drop where test {i + 1}", replace(c, tests=rest)
            swapped: FieldTest = replace(test, op=_SWAP[test.op])
            yield (
                f"swap where test {i + 1}",
                replace(c, tests=c.tests[:i] + (swapped,) + c.tests[i + 1 :]),
            )


def mutants(rules: Sequence[Rule]) -> Iterator[Mutant]:
    for index, rule in enumerate(rules):

        def with_rule(new: Rule, i: int = index) -> tuple[Rule, ...]:
            return tuple(rules[:i]) + (new,) + tuple(rules[i + 1 :])

        yield Mutant(
            f"{rule.rule_id}: remove rule", tuple(rules[:index]) + tuple(rules[index + 1 :])
        )
        for ci, condition in enumerate(rule.conditions):
            rest = rule.conditions[:ci] + rule.conditions[ci + 1 :]
            yield Mutant(
                f"{rule.rule_id}: drop condition {ci + 1}",
                with_rule(replace(rule, conditions=rest)),
            )
            for label, changed in _condition_mutants(condition):
                conditions = rule.conditions[:ci] + (changed,) + rule.conditions[ci + 1 :]
                yield Mutant(
                    f"{rule.rule_id}: condition {ci + 1} {label}",
                    with_rule(replace(rule, conditions=conditions)),
                )
