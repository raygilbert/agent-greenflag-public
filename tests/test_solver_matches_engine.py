"""Differential soundness: the solver's encoding, fed constants, decides like BuiltinEngine.

Each case is one concrete history and call. `evaluate_concrete` (the Z3 encoding the solver
searches with) and `BuiltinEngine.evaluate` must agree on allowed and on the fired rule ids.
The tables are fixed and bounded; a Z3 timeout inside evaluate_concrete is 10 s per formula and
the whole file runs in a few seconds. Cases the encoding refuses are listed apart and must come
back Unknown, never a verdict.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from itertools import product

import pytest

from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.prove.solver import Unknown, evaluate_concrete
from agent_greenflag.prove.tool_model import FieldType, ToolModel, ToolSpec
from agent_greenflag.rules import parse_rules

TEXT = FieldType.STRING
INT = FieldType.INTEGER
NUM = FieldType.NUMBER
BOOL = FieldType.BOOLEAN

FIELDS = {"s": TEXT, "i": INT, "n": NUM, "b": BOOL, "s2": TEXT, "i2": INT, "n2": NUM, "b2": BOOL}
BASE = {"s": "a", "i": 2, "n": 2.5, "b": True, "s2": "a", "i2": 2, "n2": 2, "b2": False}
RESULT_FIELDS = {"rs": TEXT, "ri": INT, "rn": NUM, "rb": BOOL}
RESULT = {"rs": "a", "ri": 2, "rn": 2.5, "rb": True}
TOOLS = ToolModel(
    tools=(
        ToolSpec("t", {**FIELDS, "k": INT}, RESULT_FIELDS, ()),
        ToolSpec("u", {"s": TEXT, "k": INT, "m": NUM}, {}, ()),
    )
)
OPS = ("==", "!=", "<", "<=", ">", ">=")
LITERALS = ('"a"', "2", "2.5", "2.0", "true", "false", '"2"')
PATTERN_OPS = ("matches", "not matches")


@dataclass(frozen=True, slots=True)
class Scenario:
    rules: str
    call_args: Mapping[str, object]
    history: tuple[Event, ...] = ()
    call_tool: str = "t"


def _event(
    args: Mapping[str, object],
    result: object = None,
    tool: str = "t",
    allowed: bool = True,
) -> Event:
    verdict = Verdict(allowed=allowed, rule_ids=(), reason="")
    return Event("s", 0, "1970-01-01T00:00:00Z", Call(tool, args), result, verdict)


def _scenario(
    rules: str,
    call_args: Mapping[str, object] | None = None,
    history: tuple[Event, ...] = (),
    call_tool: str = "t",
) -> Scenario:
    return Scenario(rules, BASE if call_args is None else call_args, history, call_tool)


def _param(scenario: Scenario) -> object:
    return pytest.param(scenario, id=scenario.rules.replace("\n", " / ")[:90])


def _engine(scenario: Scenario) -> tuple[bool, tuple[str, ...]]:
    verdict = BuiltinEngine(parse_rules(scenario.rules)).evaluate(
        scenario.history, Call(scenario.call_tool, scenario.call_args)
    )
    return verdict.allowed, verdict.rule_ids


def _solver(scenario: Scenario) -> object:
    outcome = evaluate_concrete(
        parse_rules(scenario.rules),
        TOOLS,
        scenario.history,
        Call(scenario.call_tool, scenario.call_args),
    )
    if isinstance(outcome, Verdict):
        return outcome.allowed, outcome.rule_ids
    return outcome


def _forbid(*conditions: str, name: str = "r") -> str:
    return f"forbid {name} on t when " + " and ".join(conditions)


def _past(**args: object) -> Event:
    return _event(args, RESULT)


# ---------------------------------------------------------------- table builders


def _call_vs_literal() -> Iterator[Scenario]:
    for field, op, literal in product("sinb", OPS, LITERALS):
        yield _scenario(_forbid(f"call.{field} {op} {literal}"))


def _call_vs_call() -> Iterator[Scenario]:
    for left, op, right in product("sinb", OPS, FIELDS):
        yield _scenario(_forbid(f"call.{left} {op} call.{right}"))


def _where_arg_vs_literal() -> Iterator[Scenario]:
    for field, op, literal in product("sinb", OPS, LITERALS):
        rules = _forbid(f"seen t where arg.{field} {op} {literal}")
        yield _scenario(rules, history=(_past(**BASE),))


def _where_result_vs_literal() -> Iterator[Scenario]:
    for field, op, literal in product(RESULT_FIELDS, OPS, ('"a"', "2", "2.5", "true")):
        yield _scenario(
            _forbid(f"seen t where result.{field} {op} {literal}"), history=(_past(**BASE),)
        )


def _where_vs_call_arg() -> Iterator[Scenario]:
    for field, op, right in product("sinb", OPS, "sinb"):
        rules = _forbid(f"seen t where arg.{field} {op} call.{right}")
        yield _scenario(rules, history=(_past(**BASE),))


def _pattern_cases() -> Iterator[Scenario]:
    patterns = ('"a"', '"?"', '"*"', '""', '"a*"', '"A"', '"**"', '"2"')
    for field, op, pattern in product("sinb", PATTERN_OPS, patterns):
        yield _scenario(_forbid(f"call.{field} {op} {pattern}"))
        yield _scenario(
            _forbid(f"seen t where arg.{field} {op} {pattern}"), history=(_past(**BASE),)
        )
        yield _scenario(
            _forbid(f"unseen t where arg.{field} {op} {pattern}"), history=(_past(**BASE),)
        )


def _glob_texts() -> Iterator[Scenario]:
    texts: tuple[str, ...] = ("", "a", "ab", "héllo", "日本語", "\U0001f600", "é", "a\nb")
    texts = (*texts, "a?b", "*", "ABC", "a.b", "a+b", "(a)", "^a$", "x" * 300)
    patterns: tuple[str, ...] = ("", "?", "??", "*", "h?llo", "日*", "?本?", "a?b", "a.b")
    patterns = (*patterns, "a*b", "(a)", "^a$", "abc*", "a+b", "*x", "é", "\U0001f600")
    patterns = (*patterns, "?" * 300)
    for text, pattern, op in product(texts, patterns, PATTERN_OPS):
        call = {"s": text}
        yield _scenario(_forbid(f'call.s {op} "{pattern}"'), call)
        yield _scenario(
            _forbid(f'seen t where arg.s {op} "{pattern}"'), {"s": "z"}, (_event({"s": text}),)
        )


def _look_back_shapes() -> Iterator[Scenario]:
    hits = (_past(**BASE),)
    misses = (_past(**{**BASE, "s": "zz"}),)
    for history in ((), hits, misses, hits + misses):
        for word in ("seen", "unseen"):
            yield _scenario(_forbid(f'{word} t where arg.s == "a"'), history=history)
            yield _scenario(_forbid(f"{word} t"), history=history)
            yield _scenario(_forbid(f"{word} u"), history=history)
        for op, bound in product(OPS, (0, 1, 2)):
            yield _scenario(_forbid(f'count t where arg.s == "a" {op} {bound}'), history=history)


def _event_filters() -> Iterator[Scenario]:
    base = _forbid('seen t where arg.s == "a"')
    other = _forbid('seen u where arg.s == "a"')
    count = _forbid('count t where arg.s == "a" >= 1')
    for rules in (base, other, count):
        yield _scenario(rules, history=(_event(BASE, allowed=False),))
        yield _scenario(rules, history=(_event(BASE, allowed=False), _event(BASE)))
        yield _scenario(rules, history=(_event({"s": "a"}, tool="u"),))
        yield _scenario(rules, history=(_event({}, tool="t"),))
        yield _scenario(rules)


def _missing_fields() -> Iterator[Scenario]:
    empty = (_event({}),)
    for condition in (
        'seen t where arg.s == "a"',
        'unseen t where arg.s == "a"',
        'seen t where result.rs == "a"',
        'unseen t where result.rs == "a"',
        "seen t where arg.zzz == 1",
        "unseen t where arg.zzz == 1",
        "seen t where arg.i == call.i",
        "unseen t where arg.i == call.i",
        "seen t where arg.i == call.missing",
        "unseen t where arg.i == call.missing",
        'seen t where arg.s matches "*"',
        'unseen t where arg.s not matches "x"',
        'count t where arg.s == "a" == 0',
        "call.i == 2",
        "call.zzz == 1",
        "call.zzz != 1",
        'call.zzz matches "*"',
        'call.zzz not matches "*"',
        "call.s == call.zzz",
    ):
        for call_args, history in (
            ({}, ()),
            (BASE, empty),
            ({"s": "a"}, empty),
            ({"i": 2}, (_event({"i": 2}),)),
            (BASE, (_event({}, result=None),)),
            (BASE, (_event({}, result={}),)),
            (BASE, (_event({}, result="text"),)),
            (BASE, (_event({}, result=["x"]),)),
            (BASE, (_event({"i": 2}, result={"rs": "a"}),)),
        ):
            yield _scenario(_forbid(condition), call_args, history)


def _sums() -> Iterator[Scenario]:
    amounts = (3, 4)
    plain = tuple(_event({"k": amount}) for amount in amounts)
    histories = {
        "empty": (),
        "two": plain,
        "denied": plain + (_event({"k": 100}, allowed=False),),
        "other_tool": plain + (_event({"k": 100}, tool="u"),),
        "missing": plain + (_event({}),),
        "negative": (_event({"k": -10}), _event({"k": 4})),
        "huge": (_event({"k": 2**70}),),
    }
    for history, op, bound in product(histories.values(), OPS, (7, 7.5, 0, -6, 2**70)):
        yield _scenario(_forbid(f"sum t.k {op} {bound}"), {"k": 5}, history)
        yield _scenario(_forbid(f"sum t.k + call.k {op} {bound}"), {"k": 5}, history)
        yield _scenario(_forbid(f"sum t.k + call.k {op} {bound}"), {}, history)


def _sum_amount_kinds() -> Iterator[Scenario]:
    past = (_event({"k": 3, "s": "x", "b": True, "i": 7}),)
    for field, plus, call_args in product(
        ("k", "s", "b", "i", "zzz"),
        ("", " + call.k", " + call.s", " + call.b", " + call.zzz"),
        ({"k": 5, "s": "y", "b": False}, {"k": 6, "s": "y"}, {"s": "y", "b": True}),
    ):
        yield _scenario(_forbid(f"sum t.{field}{plus} > 1"), call_args, past)
        yield _scenario(_forbid(f"sum t.{field}{plus} <= 1"), call_args, ())


def _sum_where() -> Iterator[Scenario]:
    past = (
        _event({"k": 3, "s": "a", "i": 1}, {"rs": "a"}),
        _event({"k": 4, "s": "b", "i": 2}, {"rs": "b"}),
        _event({"k": 5, "s": "a", "i": 3}, {"rs": "a"}),
        _event({"k": 9}, "text"),
    )
    for where, op in product(
        (
            ' where arg.s == "a"',
            " where arg.s == call.s",
            ' where result.rs == "a"',
            ' where arg.s != "a"',
            ' where arg.i >= 2 and arg.s == "a"',
            ' where arg.s matches "?"',
            ' where arg.s not matches "a"',
            "",
        ),
        ("<", ">=", "=="),
    ):
        for bound in (0, 7, 8, 12):
            with_call = _forbid(f"sum t.k{where} + call.k {op} {bound}")
            yield _scenario(with_call, {**BASE, "k": 4}, past)
            yield _scenario(_forbid(f"sum t.k{where} {op} {bound}"), {**BASE, "k": 4}, past)


def _number_integer_mixes() -> Iterator[Scenario]:
    values = (0, 1, 2, 2.0, 0.1, 0.5, -0.0, 2**53, 2**53 + 1, 2.0**53, 1e300, -1e300, 5e-324)
    for value, op, literal in product(values, OPS, ("2", "2.0", "0.1", "0.5", "9007199254740993")):
        yield _scenario(_forbid(f"call.n {op} {literal}"), {"n": value})
        yield _scenario(_forbid(f"call.i {op} {literal}"), {"i": int(value)})
        yield _scenario(_forbid(f"call.n {op} call.i"), {"n": value, "i": int(value)})
        yield _scenario(_forbid(f"call.n {op} call.i"), {"n": value, "i": 2})
    yield _scenario(_forbid("call.n == call.i"), {"n": 0.1, "i": 0})
    yield _scenario(_forbid("call.i == call.n"), {"i": 3, "n": 3.0})


def _multi_rule() -> Iterator[Scenario]:
    rules = "\n".join(
        (
            'forbid first on t when call.s == "a"',
            "forbid second on t when call.i > 5",
            "forbid third on u when call.k > 0",
            "forbid fourth on t",
            'forbid fifth on t when call.s != "a"',
            'permit sixth on t when call.s == "a"',
        )
    )
    for call_args in ({"s": "a", "i": 9}, {"s": "b", "i": 1}, {}, {"s": "b", "i": 7}):
        yield _scenario(rules, call_args)
    yield _scenario(rules, {"k": 1}, call_tool="u")
    yield _scenario("permit only on t", {})
    yield _scenario('forbid zz on t when call.s == "a"', {"s": "a"}, call_tool="u")


def _mismatched_data_types_in_rules() -> Iterator[Scenario]:
    # A rule compares kinds the tool model declares. Missing fields, off-type values and NaN are
    # OUTSIDE the prover's model: it assumes well-typed, complete arguments (a documented limit
    # that `check` output states). Here they only pin evaluate_concrete to the engine.
    for op in OPS:
        yield _scenario(_forbid(f"call.b {op} 1"))
        yield _scenario(_forbid(f"call.b {op} true"))
        yield _scenario(_forbid(f"call.s {op} 1"))
        yield _scenario(_forbid(f"call.i {op} true"))
        yield _scenario(_forbid(f"call.b {op} call.i"), {"b": False, "i": 0})


def _lists() -> list[object]:
    builders = (
        _call_vs_literal,
        _call_vs_call,
        _where_arg_vs_literal,
        _where_result_vs_literal,
        _where_vs_call_arg,
        _pattern_cases,
        _glob_texts,
        _look_back_shapes,
        _event_filters,
        _missing_fields,
        _sums,
        _sum_amount_kinds,
        _sum_where,
        _number_integer_mixes,
        _multi_rule,
        _mismatched_data_types_in_rules,
    )
    seen: set[str] = set()
    cases: list[object] = []
    for build in builders:
        for scenario in build():
            key = repr(scenario)
            if key not in seen:
                seen.add(key)
                cases.append(_param(scenario))
    return cases


AGREEMENT_CASES = _lists()


@pytest.mark.parametrize("scenario", AGREEMENT_CASES)
def test_solver_encoding_decides_like_the_engine(scenario: Scenario) -> None:
    assert _solver(scenario) == _engine(scenario)


# ---------------------------------------------------------------- refusals


REFUSED = (
    (_scenario('forbid r on t when call.s matches "[ab]"'), "has '['"),
    (
        _scenario(
            'forbid r on t when seen t where arg.s matches "a[bc]"', history=(_event({"s": "a"}),)
        ),
        "has '['",
    ),
    (
        _scenario(
            "forbid r on t when seen t where arg.n > 0", history=(_event({"n": float("nan")}),)
        ),
        "is not finite",
    ),
    (_scenario("forbid r on t when call.n > 0", {"n": float("nan")}), "is not finite"),
    (_scenario("forbid r on t when call.s == 1", {"s": 1}), "not of the declared type string"),
    (_scenario('forbid r on t when call.s matches "a\\\\b"'), "has a backslash"),
    (_scenario('forbid r on t when call.s == "a\\\\b"'), "string literal with a backslash"),
    (_scenario("forbid r on t when call.s matches call.s2"), "must be a string literal"),
    (
        _scenario("forbid r on t when sum t.n > 1", {"n": 1.5}, (_event({"n": 0.5}),)),
        "sum over a number field",
    ),
    (
        _scenario("forbid r on t when sum t.k + call.n > 1", {"k": 1, "n": 1.5}),
        "sum over a number field",
    ),
    (
        _scenario('forbid r on t when call.s == "a"', {"s": chr(0x30000)}),
        "U+30000 is not encodable",
    ),
    (
        _scenario('forbid r on t when call.s == "a"', {"s": "a\\u{41}"}),
        "string literal with a backslash",
    ),
    (
        _scenario('forbid r on t when call.s == "a"', {"s": "\ud800"}),
        "U+D800 is not encodable",
    ),
    (_scenario('forbid r on t when call.s matches "\U00030000"'), "U+30000 is not encodable"),
    (
        _scenario('forbid r on t when call.s == "a"', {"s": "a"}, (_event({"x": 1}),)),
        "field 'x' is not declared",
    ),
    (
        _scenario('forbid r on t when call.s == "a"', {"s": "a"}, (_event({"s": 1}),)),
        "not of the declared type string",
    ),
    (
        _scenario(
            'forbid r on t when call.s == "a"', {"s": "a"}, (_event({"s": "a"}, {"nope": 1}),)
        ),
        "field 'nope' is not declared",
    ),
    (_scenario("forbid r on t when call.i == 1", {"i": True}), "not of the declared type integer"),
    (_scenario("forbid r on t when call.i == 1", {"i": 1.0}), "not of the declared type integer"),
    (_scenario("forbid r on t when call.n == 1", {"n": float("inf")}), "is not finite"),
    (
        _scenario(
            'forbid r on t when call.s == "a"', {"s": "a"}, (_event({"s": "a"}, tool="nope"),)
        ),
        "tool 'nope' is not modeled",
    ),
    (
        _scenario('forbid r on nope when call.s == "a"', {"s": "a"}, call_tool="nope"),
        "tool 'nope' is not modeled",
    ),
)


def _refusal_reason(scenario: Scenario) -> str:
    outcome = _solver(scenario)
    return outcome.reason if isinstance(outcome, Unknown) else f"not refused: {outcome}"


@pytest.mark.parametrize(
    ("scenario", "reason"), [pytest.param(s, r, id=f"{i}-{r}") for i, (s, r) in enumerate(REFUSED)]
)
def test_encoding_refuses_what_it_cannot_represent_exactly(scenario: Scenario, reason: str) -> None:
    assert reason in _refusal_reason(scenario)


# Repro from review: the prover assumes arguments are present, but the gate does not enforce it.
# Here only the concrete encoding is pinned to the engine for the missing-argument call.
LOCK_RULES = (
    "forbid a on send when seen lock where arg.v == 1\n"
    "forbid b on send when seen lock where arg.v != 1"
)
LOCK_TOOLS = ToolModel(tools=(ToolSpec("lock", {"v": INT}, {}, ()), ToolSpec("send", {}, {}, ())))


def _decision(outcome: Verdict | Unknown) -> object:
    return (outcome.allowed, outcome.rule_ids) if isinstance(outcome, Verdict) else outcome


def test_missing_argument_in_history_is_decided_like_the_engine() -> None:
    history = (_event({}, tool="lock"),)
    call = Call("send", {})
    rules = parse_rules(LOCK_RULES)
    verdict = BuiltinEngine(rules).evaluate(history, call)
    outcome = evaluate_concrete(rules, LOCK_TOOLS, history, call)
    assert _decision(outcome) == (verdict.allowed, verdict.rule_ids)
