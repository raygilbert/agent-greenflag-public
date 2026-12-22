"""The solver: search for a short allowed call sequence that ends in a property violation.

Model: one session of up to `depth` allowed calls to modeled tools. Each step picks a tool and
unconstrained typed arguments. Its result is constrained only by the tool's `ensures` facts. A
step is allowed when no `forbid` rule fires for it, given the encoded history. This file is the
only module that imports z3 (architecture rule 4).

The encoding mirrors `agent_greenflag.engine.builtin` condition by condition:
- Every value has a static kind (the tools.yaml type), so each comparison is TRUE, FALSE or
  INDETERMINATE by kind alone, exactly as `BuiltinEngine._compare` decides it. A comparison is
  encoded as a pair of formulas (true, false); INDETERMINATE is "neither".
- A forbid fires when no condition is FALSE, so INDETERMINATE fires. The property's `never`
  clause is encoded as a forbid on its tool.
- Where-tests on earlier events keep an event only when TRUE. A field the tool does not declare is
  None in the engine, so its tests are INDETERMINATE and drop the event.
- Only allowed calls are encoded: a denied call leaves look-back state unchanged.
- `matches` becomes a Z3 regex (`*` any run, `?` any one char, other characters literal), like
  `fnmatchcase`. A pattern containing `[` (a fnmatch class) or a backslash (Z3 would read it as an
  escape), a pattern taken from a call argument, or a string literal with a backslash is refused
  with Unknown naming the rule: the encoding would not be exact.

Numbers: `integer` is Z3 Int, `number` is Z3 Real. Float literals are encoded by their exact
rational value, the way Python compares them. When a counterexample needs a fractional Real, a
second solve asks for integral values, which re-evaluate identically under the engine. A fraction
that survives is returned as a float only when that float equals it exactly; otherwise the answer
is Unknown. Real arithmetic is exact here, while the engine sums floats, so a fractional sum may
round differently: the caller must replay every counterexample through BuiltinEngine.

Readable values: after a model is found, the search is re-solved with the preference that each
string reads `<field>-<digit>` (else `value-<digit>`), kept only when still satisfiable inside the
same deadline (each re-solve capped at REFINE_CAP_S); otherwise the first model stands.

Known limit: when the model needs a fractional Real and the integral retry fails, the fraction is
kept. It is returned only when exactly a float, else the answer is Unknown (never NotFound).

Sums over a `number` field are refused with Unknown: Python sums floats, which can overflow to
inf, while Z3 Reals cannot. Sums over `integer` fields are exact on both sides.

`find_divergence` builds the same formulas for two rule sets over one set of step variables:
every call but the last allowed by both, the last denied by one and allowed by the other. It is
the search behind `greenflag diff --prove` (agent_greenflag.prove.policydiff).

`evaluate_concrete` feeds a concrete history and call to the same encoding as constants, so the
tests can compare it with BuiltinEngine. It returns Unknown for anything it cannot represent
exactly (an undeclared field, an off-type value, a non-finite number, an unmodeled tool).

Limit: a proof assumes every call's arguments are present and match the tools.yaml types. The
gate does not enforce that, so a rule set can be proved yet violated by a call with a missing or
off-type argument. Repro: tools lock{v:integer}, send{}; rules `forbid a on send when seen lock
where arg.v == 1` and `forbid b on send when seen lock where arg.v != 1`; property `never send
when seen lock` is NotFound, yet the engine allows send after a lock with v missing.

Strings: characters above U+2FFFF and lone surrogates in literals or patterns are refused (Z3
would re-encode them as escape text). A model string may contain a lone surrogate: it is returned
as is, re-evaluates correctly, but may not encode as UTF-8.

Time windows: only when a rule or the property uses `within`, each step gets an integer time in
whole seconds. The first step is anchored at WINDOW_ANCHOR and times never go backwards, so
every event is stamped and none is in the future: the engine's INDETERMINATE time cases cannot
arise. An earlier step j is inside a window of N seconds at step i when t_i - t_j <= N, the
engine's inclusive rule. A counterexample's events carry those times as UTC text, so the engine
confirms it at the same instants. Limit: a proof assumes events are stamped in order by one
clock; a trace with missing, unreadable or out-of-order times is outside the model (the engine
then fails closed). `evaluate_concrete` takes `now` and refuses a history whose times it cannot
place when a window needs them.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import assert_never, cast

import z3

from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.prove.properties import Property
from agent_greenflag.prove.tool_model import FieldType, ToolModel, ToolSpec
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
from agent_greenflag.timestamps import epoch_seconds, format_utc

RANDOM_SEED = 0
_MAX_Z3_CHAR = 0x2FFFF
CONCRETE_TIMEOUT_MS = 10_000
REFINE_CAP_S = 2.0
PLACEHOLDER_TS = "1970-01-01T00:00:00Z"
WINDOW_ANCHOR = 1_767_225_600  # 2026-01-01T00:00:00Z, the first step's time when windows apply
WINDOW_HORIZON = 100 * 366 * 86_400  # no step is more than about a century after the anchor
_ALLOWED = Verdict(allowed=True, rule_ids=(), reason="allowed: no forbid rule fired")
_NUMERIC = (FieldType.INTEGER, FieldType.NUMBER)
_READABLE_NAME = re.compile(r"[A-Za-z0-9_]+")
_UNICODE_ESCAPE = re.compile(r"\\u\{([0-9a-fA-F]+)\}")


@dataclass(frozen=True, slots=True)
class Found:
    """A shortest violating sequence of allowed calls, as events (results included)."""

    events: tuple[Event, ...]


@dataclass(frozen=True, slots=True)
class NotFound:
    """No violation exists within `depth` calls under the model. Not a proof beyond that."""

    depth: int


@dataclass(frozen=True, slots=True)
class Unknown:
    """The solver could not decide, or the encoding refused the input. Never a proof."""

    reason: str


Outcome = Found | NotFound | Unknown


class _Unsupported(Exception):
    """The encoding cannot represent something exactly. The message names the culprit."""


@dataclass(frozen=True, slots=True)
class _Val:
    kind: FieldType
    expr: z3.ExprRef


@dataclass(frozen=True, slots=True)
class _Tri:
    """A comparison outcome: `true` and `false` formulas. Neither means INDETERMINATE."""

    true: z3.BoolRef
    false: z3.BoolRef


@dataclass(frozen=True, slots=True)
class _ToolVars:
    args: Mapping[str, _Val]
    result: Mapping[str, _Val]


def find_violation(
    rules: Sequence[Rule],
    tools: ToolModel,
    prop: Property,
    *,
    depth: int,
    timeout_s: float,
    session: str = "check",
    on_depth: Callable[[int], None] | None = None,
) -> Found | NotFound | Unknown:
    """Return the shortest counterexample within `depth` calls, NotFound, or Unknown.

    Iterative deepening 1..depth under one shared timeout. Running out of time is
    Unknown("timeout"), never NotFound. `session` names the events of a counterexample.
    `on_depth`, if given, is called with each depth just before it is searched. Its exceptions
    propagate to the caller: a failing callback must never turn into a verdict.
    """
    if depth < 1:
        raise ValueError(f"depth must be at least 1, got {depth}")
    if not math.isfinite(timeout_s) or timeout_s < 0:
        raise ValueError(f"timeout_s must be finite and not negative, got {timeout_s}")
    if tools.lookup(prop.tool) is None:
        return Unknown(f"property {prop.id} names unmodeled tool {prop.tool!r}")
    deadline = time.monotonic() + timeout_s
    for steps in range(1, depth + 1):
        if deadline - time.monotonic() <= 0:
            return Unknown("timeout")
        if on_depth is not None:
            on_depth(steps)
        try:
            outcome = _search(rules, tools, prop, steps, deadline, session)
        except _Unsupported as err:
            return Unknown(str(err))
        if outcome is not None:
            return outcome
    return NotFound(depth)


def evaluate_concrete(
    rules: Sequence[Rule],
    tools: ToolModel,
    history: Sequence[Event],
    call: Call,
    *,
    now: str | None = None,
) -> Verdict | Unknown:
    """Decide a concrete call with the solver's own encoding, so it can be compared to the engine.

    Values are fed as Z3 constants through the same formulas `find_violation` builds. Only
    executed (allowed) events count, as in the engine. The verdict has the fired rule ids and
    allowed flag; its reason is not the engine's wording. Anything the encoding cannot
    represent exactly (see the module docstring), an unmodeled tool, an undeclared field, or a
    value off its declared type gives Unknown naming the culprit, never a guess. When a rule
    uses `within`, `now` and every executed event's time must be readable and not after `now`.
    """
    executed = tuple(event for event in history if event.verdict.allowed)
    try:
        fired = _Encoding.concrete(rules, tools, executed, call, now).fired_rule_ids()
    except _Unsupported as err:
        return Unknown(str(err))
    if fired:
        return Verdict(allowed=False, rule_ids=fired, reason="denied by " + ", ".join(fired))
    return _ALLOWED


def _search(
    rules: Sequence[Rule],
    tools: ToolModel,
    prop: Property,
    steps: int,
    deadline: float,
    session: str,
) -> Found | Unknown | None:
    """Solve for exactly `steps` calls. None means no violation of that length."""
    encoding = _Encoding.symbolic(rules, tools, steps, windowed=_uses_windows(rules, prop))
    return _solve(encoding, encoding.constraints(prop), deadline, session)


def find_divergence(
    denying: Sequence[Rule],
    allowing: Sequence[Rule],
    tools: ToolModel,
    *,
    steps: int,
    deadline: float,
    session: str = "diff",
) -> Found | Unknown | None:
    """Search for exactly `steps` calls on which two rule sets first disagree.

    Every call before the last is allowed by both rule sets, so both look back over the same
    executed events with the same arguments, results and times. The last call is denied by
    `denying` and allowed by `allowing`. Its result is not constrained (it has not happened
    yet), so the caller should drop it. None means no such sequence of exactly `steps` calls.
    `deadline` is a time.monotonic() value; running out of time, a solver that gives up, or an
    input the encoding refuses is Unknown, never None. Callers must replay a Found through
    BuiltinEngine with both rule sets before reporting it.
    """
    if steps < 1:
        raise ValueError(f"steps must be at least 1, got {steps}")
    if deadline - time.monotonic() <= 0:
        return Unknown("timeout")
    windowed = _uses_windows([*denying, *allowing], None)
    try:
        deny = _Encoding.symbolic(denying, tools, steps, windowed=windowed)
        allow = deny.with_rules(allowing)
        return _solve(deny, deny.divergence_constraints(allow), deadline, session)
    except _Unsupported as err:
        return Unknown(str(err))


def _solve(
    encoding: _Encoding, constraints: Sequence[z3.BoolRef], deadline: float, session: str
) -> Found | Unknown | None:
    """Solve the constraints, prefer readable integral values, and read the model's events."""
    solver = z3.Solver()
    solver.set("random_seed", RANDOM_SEED)
    solver.add(*constraints)
    verdict = _check(solver, deadline)
    if verdict != z3.sat:
        return None if verdict == z3.unsat else Unknown(_why_unknown(solver.reason_unknown()))
    model = solver.model()
    wants_integral = encoding.has_fraction(model)
    integral = encoding.integral()
    named = encoding.readable(named=True)
    plain = encoding.readable(named=False)
    # Preferences, most wanted first. Each is tried on top of the search, so any model it
    # yields satisfies every constraint. Integral stays in force unless the first model
    # needed a fraction, so a refinement never introduces one. If none holds, the first
    # model is kept.
    preferences = [[*integral, *named], [*integral, *plain]]
    if wants_integral:
        preferences += [integral, named, plain]
    for preference in preferences:
        refined = _refine(solver, preference, deadline)
        if refined is not None and (wants_integral or not encoding.has_fraction(refined)):
            model = refined
            break
    return Found(encoding.events(model, session))


def _uses_windows(rules: Sequence[Rule], prop: Property | None) -> bool:
    conditions = [c for rule in rules if rule.effect is Effect.FORBID for c in rule.conditions]
    if prop is not None:
        conditions.extend(prop.conditions)
    return any(not isinstance(c, CallTest) and c.window is not None for c in conditions)


def _refine(solver: z3.Solver, extra: Sequence[z3.BoolRef], deadline: float) -> z3.ModelRef | None:
    """Re-solve with `extra` as assumptions: the new model if still sat, else None.

    Capped at REFINE_CAP_S and by the shared deadline. Running out of time or an unknown
    answer is None too, never a guess.
    """
    capped = min(deadline, time.monotonic() + REFINE_CAP_S)
    return solver.model() if _check(solver, capped, *extra) == z3.sat else None


def _check(solver: z3.Solver, deadline: float, *assumptions: z3.BoolRef) -> z3.CheckSatResult:
    remaining_ms = int((deadline - time.monotonic()) * 1000)
    solver.set("timeout", max(1, remaining_ms))
    return solver.check(*assumptions)


def _why_unknown(reason: str) -> str:
    if "timeout" in reason or "canceled" in reason:
        return "timeout"
    return f"solver gave up: {reason}"


def _equal(left: z3.ExprRef, right: z3.ExprRef) -> z3.BoolRef:
    # z3 overloads == to build a formula, which typing cannot express without overriding
    # object.__eq__ with an incompatible return type.
    return cast(z3.BoolRef, left == right)


def _indeterminate() -> _Tri:
    return _Tri(z3.BoolVal(False), z3.BoolVal(False))


def _decided(holds: z3.BoolRef) -> _Tri:
    return _Tri(holds, z3.Not(holds))


def _all(parts: Sequence[z3.BoolRef]) -> z3.BoolRef:
    return z3.And(*parts) if parts else z3.BoolVal(True)


def _any(parts: Sequence[z3.BoolRef]) -> z3.BoolRef:
    return z3.Or(*parts) if parts else z3.BoolVal(False)


def _make_var(name: str, kind: FieldType) -> _Val:
    match kind:
        case FieldType.INTEGER:
            return _Val(kind, z3.Int(name))
        case FieldType.NUMBER:
            return _Val(kind, z3.Real(name))
        case FieldType.STRING:
            return _Val(kind, z3.String(name))
        case FieldType.BOOLEAN:
            return _Val(kind, z3.Bool(name))
    assert_never(kind)


def _literal(value: Scalar, where: str) -> _Val:
    if isinstance(value, bool):
        return _Val(FieldType.BOOLEAN, z3.BoolVal(value))
    if isinstance(value, int):
        return _Val(FieldType.INTEGER, z3.IntVal(value))
    if isinstance(value, float):
        try:
            exact = Fraction(value)
        except (ValueError, OverflowError):
            raise _Unsupported(f"{where}: number {value!r} is not finite") from None
        return _Val(FieldType.NUMBER, z3.RealVal(f"{exact.numerator}/{exact.denominator}"))
    return _string(value, where)


def _string(value: str, where: str) -> _Val:
    if "\\" in value:
        raise _Unsupported(f"{where}: string literal with a backslash is not encodable")
    _refuse_wide_chars(value, where)
    return _Val(FieldType.STRING, z3.StringVal(value))


def _refuse_wide_chars(text: str, where: str) -> None:
    """Z3 re-encodes code points above U+2FFFF and surrogates as `\\u{..}` text."""
    for char in text:
        if ord(char) > _MAX_Z3_CHAR or 0xD800 <= ord(char) <= 0xDFFF:
            raise _Unsupported(f"{where}: character U+{ord(char):04X} is not encodable")


def _constants(
    types: Mapping[str, FieldType], values: Mapping[str, object], where: str
) -> dict[str, _Val]:
    """Concrete `values` as constants of the declared `types`. A missing field stays absent,
    like the engine's None. A value the model cannot type exactly is refused.

    A declared dotted name such as `details.kind` is read the way the engine reads it: from a
    flat key of that name or by walking nested mappings. Two different values for one name are
    ambiguous to the engine, so they are refused here.
    """
    found: dict[str, object] = {}
    for name, value in _leaves(types, values, "", where):
        if name in found and not _same(found[name], value):
            raise _Unsupported(f"{where}: field {name!r} has two different values")
        found[name] = value
    return {name: _constant(types[name], v, f"{where} {name}") for name, v in found.items()}


def _leaves(
    types: Mapping[str, FieldType], values: Mapping[str, object], prefix: str, where: str
) -> list[tuple[str, object]]:
    """Each declared field found in values, with its value, walking into nested mappings."""
    found: list[tuple[str, object]] = []
    for key, value in values.items():
        name = prefix + key
        if name in types:
            found.append((name, value))
        elif isinstance(value, Mapping) and any(t.startswith(name + ".") for t in types):
            found.extend(_leaves(types, value, name + ".", where))
        else:
            raise _Unsupported(f"{where}: field {name!r} is not declared in the tool model")
    return found


def _same(left: object, right: object) -> bool:
    return type(left) is type(right) and left == right


def _nested(flat: Mapping[str, object]) -> dict[str, object]:
    """Dotted names back into nested mappings, the shape a real call would have."""
    found: dict[str, object] = {}
    for name, value in flat.items():
        *path, leaf = name.split(".")
        here = found
        for part in path:
            child = here.setdefault(part, {})
            if not isinstance(child, dict):
                raise _Unsupported(f"field {name!r} clashes with field {part!r}")
            here = child
        here[leaf] = value
    return found


def _constant(kind: FieldType, value: object, where: str) -> _Val:
    match kind:
        case FieldType.STRING if isinstance(value, str):
            return _string(value, where)
        case FieldType.BOOLEAN if isinstance(value, bool):
            return _Val(kind, z3.BoolVal(value))
        case FieldType.INTEGER if isinstance(value, int) and not isinstance(value, bool):
            return _Val(kind, z3.IntVal(value))
        case FieldType.NUMBER if isinstance(value, int | float) and not isinstance(value, bool):
            try:
                exact = Fraction(value)
            except (ValueError, OverflowError):
                raise _Unsupported(f"{where}: number {value!r} is not finite") from None
            return _Val(kind, z3.RealVal(f"{exact.numerator}/{exact.denominator}"))
    raise _Unsupported(f"{where}: value {value!r} is not of the declared type {kind.value}")


def _result_fields(result: object) -> Mapping[str, object]:
    """The engine reads fields only from a mapping result; anything else has no fields."""
    return result if isinstance(result, Mapping) else {}


def _is_true(formula: z3.BoolRef) -> bool:
    """Decide a formula over constants only: with no free variables it is sat or unsat."""
    solver = z3.Solver()
    solver.set("timeout", CONCRETE_TIMEOUT_MS)
    solver.add(formula)
    verdict = solver.check()
    if verdict == z3.unknown:
        raise _Unsupported(f"solver gave up on a concrete formula: {solver.reason_unknown()}")
    return verdict == z3.sat


def _glob_regex(pattern: str) -> z3.ReRef:
    """`*` any run, `?` any one char, else literal: fnmatchcase without character classes."""
    any_char = z3.AllChar(z3.ReSort(z3.StringSort()))
    parts: list[z3.ReRef] = []
    for char in pattern:
        if char == "*":
            parts.append(z3.Star(any_char))
        elif char == "?":
            parts.append(any_char)
        else:
            parts.append(z3.Re(z3.StringVal(char)))
    if not parts:
        return z3.Re(z3.StringVal(""))
    return parts[0] if len(parts) == 1 else z3.Concat(*parts)


def _ordered(op: Op, left: z3.ExprRef, right: z3.ExprRef) -> z3.BoolRef:
    match op:
        case Op.EQ:
            return _equal(left, right)
        case Op.NE:
            return z3.Not(_equal(left, right))
        case Op.LT:
            return cast(z3.ArithRef, left) < right
        case Op.LE:
            return cast(z3.ArithRef, left) <= right
        case Op.GT:
            return cast(z3.ArithRef, left) > right
        case Op.GE:
            return cast(z3.ArithRef, left) >= right
        case Op.MATCHES | Op.NOT_MATCHES:
            return z3.BoolVal(False)


def _compare(
    left: _Val | None, op: Op, operand: Scalar | CallRef, call: _ToolVars | None, where: str
) -> _Tri:
    """`left op operand` as the engine decides it. `call` supplies `call.<name>` operands."""
    if op in (Op.MATCHES, Op.NOT_MATCHES):
        return _glob(left, op, operand, where)
    if isinstance(operand, CallRef):
        right = None if call is None else call.args.get(operand.name)
    else:
        right = _literal(operand, where)
    if left is None or right is None:
        return _indeterminate()
    if left.kind in _NUMERIC and right.kind in _NUMERIC:
        return _decided(_ordered(op, left.expr, right.expr))
    plain = left.kind is right.kind and left.kind in (FieldType.STRING, FieldType.BOOLEAN)
    if plain and op in (Op.EQ, Op.NE):
        return _decided(_ordered(op, left.expr, right.expr))
    return _indeterminate()


def _glob(left: _Val | None, op: Op, pattern: Scalar | CallRef, where: str) -> _Tri:
    if isinstance(pattern, CallRef):
        raise _Unsupported(f"{where}: the pattern of matches must be a string literal")
    if not isinstance(pattern, str):
        return _indeterminate()
    if "[" in pattern:
        raise _Unsupported(f"{where}: pattern {pattern!r} has '[', which is not encodable")
    if "\\" in pattern:
        raise _Unsupported(f"{where}: pattern {pattern!r} has a backslash, not encodable")
    _refuse_wide_chars(pattern, where)
    if left is None or left.kind is not FieldType.STRING:
        return _indeterminate()
    hit = z3.InRe(left.expr, _glob_regex(pattern))
    return _decided(hit if op is Op.MATCHES else z3.Not(hit))


class _Encoding:
    """The formulas for one search length, built once and read in one of two modes.

    Symbolic mode (`symbolic`): constraints(), events() and integral() are the readers the search
    uses. Concrete mode (`concrete`): fired_rule_ids() is the reader evaluate_concrete uses.
    """

    def __init__(
        self,
        rules: Sequence[Rule],
        tools: ToolModel,
        steps: int,
        selector: Sequence[z3.ArithRef],
        tool_vars: Mapping[tuple[int, str], _ToolVars],
        times: Sequence[z3.ArithRef] | None = None,
    ) -> None:
        self._forbids = tuple(rule for rule in rules if rule.effect is Effect.FORBID)
        self._tools = tools
        self._steps = steps
        self._selector = selector
        self._vars = tool_vars
        self._times = times

    @classmethod
    def symbolic(
        cls, rules: Sequence[Rule], tools: ToolModel, steps: int, *, windowed: bool = False
    ) -> _Encoding:
        """Unconstrained tool choices and typed arguments for each of `steps` calls.

        `windowed` adds an integer time per step, for rules or a property that use `within`.
        """
        selector = [z3.Int(f"tool_{i}") for i in range(steps)]
        tool_vars: dict[tuple[int, str], _ToolVars] = {}
        for i in range(steps):
            for spec in tools.tools:
                tool_vars[(i, spec.name)] = _ToolVars(
                    {a: _make_var(f"s{i}_{spec.name}_arg_{a}", k) for a, k in spec.args.items()},
                    {r: _make_var(f"s{i}_{spec.name}_res_{r}", k) for r, k in spec.result.items()},
                )
        times = [z3.Int(f"time_{i}") for i in range(steps)] if windowed else None
        return cls(rules, tools, steps, selector, tool_vars, times)

    @classmethod
    def concrete(
        cls,
        rules: Sequence[Rule],
        tools: ToolModel,
        executed: Sequence[Event],
        call: Call,
        now: str | None = None,
    ) -> _Encoding:
        """Known constants for `executed` events followed by the call being decided."""
        steps = [*(e.call.tool for e in executed), call.tool]
        selector: list[z3.ArithRef] = []
        tool_vars: dict[tuple[int, str], _ToolVars] = {}
        for i, tool in enumerate(steps):
            spec = tools.lookup(tool)
            if spec is None:
                raise _Unsupported(f"tool {tool!r} is not modeled")
            selector.append(z3.IntVal(tools.tools.index(spec)))
            event = executed[i] if i < len(executed) else None
            args = call.args if event is None else event.call.args
            result = {} if event is None else _result_fields(event.result)
            for other in tools.tools:  # tools not chosen at this step have no values
                tool_vars[(i, other.name)] = _ToolVars({}, {})
            tool_vars[(i, tool)] = _ToolVars(
                _constants(spec.args, args, f"{tool} argument"),
                _constants(spec.result, result, f"{tool} result"),
            )
        times = _concrete_times(executed, now) if _uses_windows(rules, None) else None
        return cls(rules, tools, len(steps), selector, tool_vars, times)

    def fired_rule_ids(self) -> tuple[str, ...]:
        """Ids of the forbids that fire for the last call, in rule order."""
        last = self._steps - 1
        return tuple(
            rule.rule_id
            for rule in self._forbids
            if _is_true(self._fires(rule.tool, rule.conditions, last, f"rule {rule.rule_id}"))
        )

    def with_rules(self, rules: Sequence[Rule]) -> _Encoding:
        """Another rule set over the same variables: the same calls, results and times."""
        return _Encoding(rules, self._tools, self._steps, self._selector, self._vars, self._times)

    def divergence_constraints(self, allowing: _Encoding) -> list[z3.BoolRef]:
        """Every call but the last allowed under both encodings; the last denied here, allowed
        under `allowing`. The last call's result gets no `ensures` facts: it is not known yet."""
        known = len(self._tools.tools)
        found: list[z3.BoolRef] = [z3.BoolVal(known > 0)]
        found.extend(self._time_order())
        last = self._steps - 1
        for i in range(self._steps):
            found.append(z3.And(self._selector[i] >= 0, self._selector[i] < known))
            if i < last:
                found.extend(self._ensured(i))
                found.append(z3.Not(self._any_forbid_fires(i)))
                found.append(z3.Not(allowing._any_forbid_fires(i)))
        found.append(self._any_forbid_fires(last))
        found.append(z3.Not(allowing._any_forbid_fires(last)))
        return found

    def constraints(self, prop: Property) -> list[z3.BoolRef]:
        known = len(self._tools.tools)
        found: list[z3.BoolRef] = [z3.BoolVal(known > 0)]
        found.extend(self._time_order())
        for i in range(self._steps):
            found.append(z3.And(self._selector[i] >= 0, self._selector[i] < known))
            found.extend(self._ensured(i))
            found.append(z3.Not(self._any_forbid_fires(i)))
        last = self._steps - 1
        where = f"property {prop.id}"
        found.append(self._fires(prop.tool, prop.conditions, last, where))
        return found

    def _time_order(self) -> list[z3.BoolRef]:
        """The first step at the anchor, and no step earlier than the one before it."""
        if self._times is None or not self._times:
            return []
        found: list[z3.BoolRef] = [_equal(self._times[0], z3.IntVal(WINDOW_ANCHOR))]
        for before, after in zip(self._times, self._times[1:], strict=False):
            found.append(after >= before)
        found.append(self._times[-1] <= WINDOW_ANCHOR + WINDOW_HORIZON)
        return found

    def has_fraction(self, model: z3.ModelRef) -> bool:
        for spec_vars in self._vars.values():
            for val in (*spec_vars.args.values(), *spec_vars.result.values()):
                if val.kind is FieldType.NUMBER and _as_fraction(model, val).denominator != 1:
                    return True
        return False

    def integral(self) -> list[z3.BoolRef]:
        return [
            z3.IsInt(val.expr)
            for spec_vars in self._vars.values()
            for val in (*spec_vars.args.values(), *spec_vars.result.values())
            if val.kind is FieldType.NUMBER
        ]

    def readable(self, *, named: bool) -> list[z3.BoolRef]:
        """Prefer strings that read well: `<field>-<digit>` when `named`, else `value-<digit>`.

        Only a preference: the caller drops it when it cannot hold alongside the search."""
        found: list[z3.BoolRef] = []
        for spec_vars in self._vars.values():
            for fields in (spec_vars.args, spec_vars.result):
                for name, val in fields.items():
                    if val.kind is not FieldType.STRING:
                        continue
                    stem = name if named and _READABLE_NAME.fullmatch(name) else "value"
                    choices = [_equal(val.expr, z3.StringVal(f"{stem}-{d}")) for d in range(10)]
                    found.append(_any(choices))
        return found

    def events(self, model: z3.ModelRef, session: str) -> tuple[Event, ...]:
        found: list[Event] = []
        for i in range(self._steps):
            index = model.eval(self._selector[i], model_completion=True)
            if not isinstance(index, z3.IntNumRef):
                raise _Unsupported("solver returned a non-integer tool choice")
            spec = self._tools.tools[index.as_long()]
            tool_vars = self._vars[(i, spec.name)]
            call = Call(
                spec.name, _nested({n: _python(model, v) for n, v in tool_vars.args.items()})
            )
            result = _nested({n: _python(model, v) for n, v in tool_vars.result.items()})
            found.append(Event(session, i, self._stamp(model, i), call, result, _ALLOWED))
        return tuple(found)

    def _stamp(self, model: z3.ModelRef, step: int) -> str:
        if self._times is None:
            return PLACEHOLDER_TS
        value = model.eval(self._times[step], model_completion=True)
        if not isinstance(value, z3.IntNumRef):
            raise _Unsupported("solver returned a non-integer step time")
        try:
            return format_utc(value.as_long())
        except ValueError as err:
            raise _Unsupported(f"solver returned an unusable step time: {err}") from None

    def _chosen(self, step: int, tool: str) -> z3.BoolRef:
        index = next(k for k, spec in enumerate(self._tools.tools) if spec.name == tool)
        return _equal(self._selector[step], z3.IntVal(index))

    def _ensured(self, step: int) -> list[z3.BoolRef]:
        found: list[z3.BoolRef] = []
        for spec in self._tools.tools:
            vars_here = self._vars[(step, spec.name)]
            where = f"tool {spec.name}"
            facts = [
                _compare(
                    vars_here.result.get(fact.field.name), fact.op, fact.value, vars_here, where
                ).true
                for fact in spec.ensures
            ]
            found.append(z3.Implies(self._chosen(step, spec.name), _all(facts)))
        return found

    def _any_forbid_fires(self, step: int) -> z3.BoolRef:
        return _any(
            [
                self._fires(rule.tool, rule.conditions, step, f"rule {rule.rule_id}")
                for rule in self._forbids
            ]
        )

    def _fires(
        self, tool: str, conditions: Sequence[Condition], step: int, where: str
    ) -> z3.BoolRef:
        """The call at `step` is to `tool` and no condition is FALSE: the engine's `_fires`."""
        if self._tools.lookup(tool) is None:
            return z3.BoolVal(False)
        call = self._vars[(step, tool)]
        parts = [self._chosen(step, tool)]
        parts.extend(z3.Not(self._holds(c, step, call, where).false) for c in conditions)
        return _all(parts)

    def _holds(self, condition: Condition, step: int, call: _ToolVars, where: str) -> _Tri:
        match condition:
            case Seen(tool=tool, tests=tests, expected=expected, window=window):
                hit = _any(self._matching(tool, tests, step, call, where, window))
                return _decided(hit if expected else z3.Not(hit))
            case Count(tool=tool, tests=tests, op=op, bound=bound, window=window):
                hits = self._matching(tool, tests, step, call, where, window)
                total = sum((z3.If(h, z3.IntVal(1), z3.IntVal(0)) for h in hits), z3.IntVal(0))
                return _compare(_Val(FieldType.INTEGER, total), op, bound, call, where)
            case Sum():
                return self._sum(condition, step, call, where)
            case CallTest(name=name, op=op, value=value):
                return _compare(call.args.get(name), op, value, call, where)
        assert_never(condition)

    def _sum(self, condition: Sum, step: int, call: _ToolVars, where: str) -> _Tri:
        extra: z3.ArithRef | None = None
        if condition.plus_call is not None:
            plus = call.args.get(condition.plus_call)
            if plus is None or plus.kind not in _NUMERIC:
                return _indeterminate()
            _refuse_number_sum(plus, where)
            extra = cast(z3.ArithRef, plus.expr)
        hits = self._matching(condition.tool, condition.tests, step, call, where, condition.window)
        earlier = self._tools.lookup(condition.tool)
        total: z3.ArithRef = z3.IntVal(0)
        bad: list[z3.BoolRef] = []
        for j, hit in enumerate(hits):
            amount = self._amount(earlier, j, condition.field)
            if amount is None or amount.kind not in _NUMERIC:
                bad.append(hit)
            else:
                _refuse_number_sum(amount, where)
                total = total + z3.If(hit, cast(z3.ArithRef, amount.expr), z3.IntVal(0))
        if extra is not None:
            total = total + extra
        outcome = _compare(
            _Val(FieldType.NUMBER, total), condition.op, condition.bound, call, where
        )
        usable = z3.Not(_any(bad))
        return _Tri(z3.And(usable, outcome.true), z3.And(usable, outcome.false))

    def _amount(self, spec: ToolSpec | None, step: int, field: str) -> _Val | None:
        if spec is None:
            return None
        return self._vars[(step, spec.name)].args.get(field)

    def _matching(
        self,
        tool: str,
        tests: Sequence[FieldTest],
        step: int,
        call: _ToolVars,
        where: str,
        window: int | None = None,
    ) -> list[z3.BoolRef]:
        """For each earlier step j: it is an executed `tool` event passing every test, and
        inside the window when there is one."""
        if any(test.field.source == "outcome" for test in tests):
            raise _Unsupported("tool outcomes are not modeled")
        spec = self._tools.lookup(tool)
        if spec is None:
            return []
        if window is not None and self._times is None:
            raise _Unsupported(f"{where}: a time window needs step times")
        hits: list[z3.BoolRef] = []
        for j in range(step):
            earlier = self._vars[(j, spec.name)]
            parts = [self._chosen(j, spec.name)]
            if window is not None and self._times is not None:
                # t_step - t_j <= window, written with the operators the z3 stubs declare.
                parts.append(self._times[j] + window >= self._times[step])
            parts.extend(
                _compare(_field(t.field, earlier), t.op, t.value, call, where).true for t in tests
            )
            hits.append(_all(parts))
        return hits


def _concrete_times(executed: Sequence[Event], now: str | None) -> list[z3.ArithRef]:
    """Each executed event's time and then `now`, as constants. Refuses what the engine would
    treat as unknowable, since the encoding has no INDETERMINATE time."""
    now_s = None if now is None else epoch_seconds(now)
    if now_s is None:
        raise _Unsupported(f"the time of the call being decided is not usable: {now!r}")
    found: list[z3.ArithRef] = []
    for event in executed:
        then = epoch_seconds(event.ts)
        if then is None or then > now_s:
            raise _Unsupported(f"event {event.seq} has a missing, unreadable or future time")
        found.append(z3.IntVal(then))
    found.append(z3.IntVal(now_s))
    return found


def _refuse_number_sum(value: _Val, where: str) -> None:
    """Python sums floats, which can overflow to inf; Z3 Reals cannot. Ints are exact."""
    if value.kind is FieldType.NUMBER:
        raise _Unsupported(f"{where}: sum over a number field is not exact (float overflow)")


def _field(field: Field, earlier: _ToolVars) -> _Val | None:
    source = earlier.args if field.source == "arg" else earlier.result
    return source.get(field.name)


def _as_fraction(model: z3.ModelRef, val: _Val) -> Fraction:
    value = model.eval(val.expr, model_completion=True)
    if not isinstance(value, z3.RatNumRef):
        raise _Unsupported("solver returned a non-rational value for a number")
    return Fraction(value.numerator_as_long(), value.denominator_as_long())


def _python(model: z3.ModelRef, val: _Val) -> object:
    """A model value as the Python value the engine would see."""
    value = model.eval(val.expr, model_completion=True)
    match val.kind:
        case FieldType.INTEGER:
            if not isinstance(value, z3.IntNumRef):
                raise _Unsupported("solver returned a non-integer value for an integer")
            return value.as_long()
        case FieldType.NUMBER:
            exact = _as_fraction(model, val)
            if exact.denominator == 1:
                return exact.numerator
            approx = float(exact)
            if Fraction(approx) != exact:
                raise _Unsupported(f"model value {exact} is not exactly a float")
            return approx
        case FieldType.BOOLEAN:
            return z3.is_true(value)
        case FieldType.STRING:
            if not isinstance(value, z3.SeqRef):
                raise _Unsupported("solver returned a non-string value for a string")
            return _UNICODE_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), value.as_string())
    assert_never(val.kind)
