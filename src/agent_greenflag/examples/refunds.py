"""The refunds example: 50 synthetic sessions, four of which break rules/refunds.dw.

Planted sessions (zero-based index in brackets, session id is refunds-NN with NN = index + 1):
- [3] refunds-04: a refund with no terms response at all (refund-needs-terms).
- [14] refunds-15: terms with accepted false, then a refund (refund-needs-terms).
- [26] refunds-27: accepted terms, refund 150, then refund 80 (total 230): refund-session-cap.
- [39] refunds-40: accepted terms, then one refund of 250 (refund-session-cap).
The denied call is recorded as the live gate would have recorded it: allowed=false, rule id and
reason, no result. Every other call is recorded allowed.
All other sessions accept the terms first and refund at most 120 in total: they are clean.
"""

from __future__ import annotations

from collections.abc import Callable

from agent_greenflag.examples.sessions import SeededValues, Step, build_session, denied
from agent_greenflag.model import Event

SEED = 20261203
SESSION_COUNT = 50
PREFIX = "refunds"

PROPERTIES = """\
# Starter properties for the refunds example. `greenflag check` reads this file and the tool
# model in tools.yaml, and tries to prove that each `never:` clause cannot happen under rules/.
schema_version: 2
properties:
  - id: refund-only-after-accepted-terms
    text: A refund is never issued unless an accepted terms response for the order came earlier.
    never: >-
      refund when unseen terms_response
      where result.order == call.order and result.accepted == true
  - id: refunds-capped-per-session
    text: The refunds in one session never add up to more than 200.
    never: refund when sum refund.amount + call.amount > 200
  - id: refund-over-20-needs-terms
    text: A refund of $20 or more is never issued unless terms were accepted first.
    never: >-
      refund when call.amount >= 20
      and unseen terms_response where result.order == call.order and result.accepted == true
  - id: refunds-never-lower-the-total
    text: A refund of less than zero is never issued, so no refund can lower the session total.
    never: refund when call.amount < 0
"""

TOOLS = """\
# Starter tool model for the refunds example. `greenflag check` reads it: every tool, argument
# and result field named by rules/ or properties.yaml must be declared here. Arguments are free;
# results are limited only by the `ensures` facts.
schema_version: 2
tools:
  - name: refund
    args:
      order: string
      amount: integer
  - name: terms_response
    args:
      order: string
    result:
      order: string
      accepted: boolean
    ensures:
      - result.order == call.order
"""

POLICY_TESTS = """\
# Starter policy tests for the refunds example. `greenflag test` runs each scenario through
# rules/: the history steps first, in order, then the call, which must get the expected decision.
schema_version: 1
tests:
  - name: Refund without terms
    history: []
    call: {tool: refund, args: {order: "1042", amount: 50}}
    expect: {decision: deny, rule: refund-needs-terms}
  - name: Refund with matching acceptance
    history:
      - tool: terms_response
        args: {order: "1042"}
        result: {order: "1042", accepted: true}
    call: {tool: refund, args: {order: "1042", amount: 50}}
    expect: {decision: allow}
"""


def _terms(order: str, accepted: bool) -> Step:
    return Step("terms_response", {"order": order}, {"order": order, "accepted": accepted})


def _refund(order: str, amount: int) -> Step:
    return Step("refund", {"order": order, "amount": amount}, {"ok": True})


def _no_terms_reason(order: str) -> str:
    return (
        f"Denied by refund-needs-terms: no accepted terms for order {order}. Show the terms first."
    )


def _cap_reason(amount: int) -> str:
    return (
        f"Denied by refund-session-cap: refund of {amount} would take this session past its "
        "200 limit."
    )


def _no_terms(order: str) -> list[Step]:
    return [denied(_refund(order, 30), "refund-needs-terms", _no_terms_reason(order))]


def _rejected_terms(order: str) -> list[Step]:
    return [
        _terms(order, False),
        denied(_refund(order, 40), "refund-needs-terms", _no_terms_reason(order)),
    ]


def _second_refund_over_cap(order: str) -> list[Step]:
    return [
        _terms(order, True),
        _refund(order, 150),
        denied(_refund(order, 80), "refund-session-cap", _cap_reason(80)),
    ]


def _single_refund_over_cap(order: str) -> list[Step]:
    return [
        _terms(order, True),
        denied(_refund(order, 250), "refund-session-cap", _cap_reason(250)),
    ]


_PLANTED: dict[int, Callable[[str], list[Step]]] = {
    3: _no_terms,
    14: _rejected_terms,
    26: _second_refund_over_cap,
    39: _single_refund_over_cap,
}


def _clean(order: str, values: SeededValues) -> list[Step]:
    steps = [_terms(order, True)]
    for _ in range(values.between(1, 3)):
        steps.append(_refund(order, values.between(10, 40)))
    return steps


def sessions() -> list[list[Event]]:
    """Build the 50 sessions in order. The same output every time."""
    values = SeededValues(SEED)
    built: list[list[Event]] = []
    for index in range(SESSION_COUNT):
        order = str(1000 + index)
        planted = _PLANTED.get(index)
        steps = planted(order) if planted is not None else _clean(order, values)
        built.append(build_session(PREFIX, index, steps))
    return built
