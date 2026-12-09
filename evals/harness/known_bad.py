"""Known-bad builds: agent-greenflag broken on purpose, in-process. The suite must fail each one.

Each build patches one module attribute for the length of a run and names the evals expected to
catch it. A build the suite does not catch means the evals stopped measuring that bug.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import dataclass

import z3

from agent_greenflag.engine import builtin
from agent_greenflag.gate import core, hook
from agent_greenflag.learn import mine
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.prove import solver
from agent_greenflag.rules import Op


@contextlib.contextmanager
def _patched(target: object, name: str, value: object) -> Iterator[None]:
    old = getattr(target, name)
    setattr(target, name, value)
    try:
        yield
    finally:
        setattr(target, name, old)


@dataclass(frozen=True)
class KnownBad:
    id: str
    text: str
    patch: Callable[[], contextlib.AbstractContextManager[None]]
    caught_by: tuple[str, ...]


def _always_safe(*_args: object, depth: int = 8, **_kw: object) -> solver.Outcome:
    return solver.NotFound(depth)


_real_ordered = solver._ordered


def _ordered_off_by_one(op: Op, left: z3.ExprRef, right: z3.ExprRef) -> z3.BoolRef:
    if op is Op.GE:
        return _real_ordered(Op.GT, left, right)
    return _real_ordered(op, left, right)


def _fails_open(err: Exception) -> Verdict:
    return Verdict(allowed=True, rule_ids=(), reason=f"allowed despite {type(err).__name__}")


def _counts_blocked(self: builtin.BuiltinEngine, history: Sequence[Event], call: Call) -> Verdict:
    everything = [
        Event(
            e.session,
            e.seq,
            e.ts,
            e.call,
            e.result,
            Verdict(allowed=True, rule_ids=(), reason="treated as run"),
        )
        for e in history
    ]
    return _real_evaluate(self, everything, call)


_real_evaluate = builtin.BuiltinEngine.evaluate


def _no_history(_path: object) -> list[Event]:
    return []


def _every_pattern(
    tool: str,
    required: str,
    join: str | None,
    normal: Sequence[mine._SessionIndex],
    incident: Sequence[mine._SessionIndex],
) -> mine.Candidate | None:
    """mine._candidate without the habit guard: a pattern nobody broke is still proposed."""
    with_target = [s for s in normal if s.has(tool)]
    contradicting = sum(s.breaks(tool, required, join) for s in with_target)
    if contradicting or len(with_target) < mine.MIN_SUPPORTING_SESSIONS:
        return None
    rule = mine.build_precedes_rule(tool, required, join)
    broken_by = sorted(s.session_id for s in incident if s.breaks(tool, required, join))
    return mine.Candidate(
        kind="precedes",
        tool=tool,
        condition=rule.condition,
        rule_id=rule.rule_id,
        rule=rule.text,
        required_tool=required,
        join_arg=join,
        sessions_with_target=len(with_target),
        supporting=len(with_target),
        contradicting=0,
        examples=tuple(broken_by[: mine.MAX_EXAMPLES]),
    )


@contextlib.contextmanager
def _learner_every_pattern() -> Iterator[None]:
    with _patched(mine, "_candidate", _every_pattern), _patched(mine, "OPENER_SHARE", 2.0):
        yield


BUILDS: tuple[KnownBad, ...] = (
    KnownBad(
        "prover-always-safe",
        "the prover answers safe to every question",
        lambda: _patched(solver, "find_violation", _always_safe),
        ("E8", "E9", "E12"),
    ),
    KnownBad(
        "encoding-off-by-one",
        "the Z3 encoding reads >= as >, the way a window off by one minute would misplace its edge",
        lambda: _patched(solver, "_ordered", _ordered_off_by_one),
        ("E6", "E9"),
    ),
    KnownBad(
        "gate-fails-open",
        "the gate allows a call when the engine raises",
        lambda: _patched(core, "_gate_error", _fails_open),
        ("E3",),
    ),
    KnownBad(
        "engine-counts-blocked-calls",
        "look-back counts calls the gate blocked",
        lambda: _patched(builtin.BuiltinEngine, "evaluate", _counts_blocked),
        ("E1", "E2", "E6"),
    ),
    KnownBad(
        "hook-forgets-history",
        "the hook decides each call with no session history",
        lambda: _patched(hook, "read_history", _no_history),
        ("E4",),
    ),
    KnownBad(
        "learner-every-pattern",
        "the learner proposes every pattern it sees",
        _learner_every_pattern,
        ("E14", "E15"),
    ),
)


def build_ids() -> Collection[str]:
    return [b.id for b in BUILDS]
