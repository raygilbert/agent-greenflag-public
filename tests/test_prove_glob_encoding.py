"""T91: the solver's `matches` decides exactly as fnmatchcase does for `*`, `?` and literals.

Each case is one rule with one `matches` (or `not matches`) condition, decided by evaluate_concrete,
the solver's own encoding fed with constants. The shapes cover every branch of the encoding: no
star, one star, two stars with a middle literal, three or more stars, and any pattern with `?`.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
from itertools import product

import pytest

from agent_greenflag.model import Call
from agent_greenflag.prove.solver import Unknown, evaluate_concrete
from agent_greenflag.prove.tool_model import FieldType, ToolModel, ToolSpec
from agent_greenflag.rules import parse_rules

TOOLS = ToolModel(tools=(ToolSpec("t", {"s": FieldType.STRING}, {}, ()),))

SHAPES = (
    "git push*",
    "* --force*",
    "*:main*",
    "*/heads/main*",
    "git push* --force* main*",
    "a*a",
    "aa*a",
    "*a*b*a*",
    "a*b*",
    "?a*",
    "a?*b",
)
PATTERNS = sorted(
    {"".join(p) for n in range(4) for p in product("ab*", repeat=n)}
    | {"".join(p) for n in range(1, 3) for p in product("ab*?", repeat=n)}
    | set(SHAPES)
)
TEXTS = ["".join(p) for n in range(4) for p in product("ab", repeat=n)] + [
    "git push origin --force main",
    "git push --force origin main",
    "git push origin +main",
    "git push -f origin HEAD:main",
    "git push origin main-fix",
    "feature/main-page",
    "a\nb",
]


def _fires(pattern: str, text: str, op: str) -> bool:
    rules = parse_rules(f'forbid r on t when call.s {op} "{pattern}"')
    verdict = evaluate_concrete(rules, TOOLS, (), Call("t", {"s": text}))
    assert not isinstance(verdict, Unknown), f"{op} {pattern!r} gave {verdict}"
    return not verdict.allowed


@pytest.mark.parametrize("pattern", PATTERNS)
def test_matches_agrees_with_fnmatchcase(pattern: str) -> None:
    for text in TEXTS:
        expected = fnmatchcase(text, pattern)
        assert _fires(pattern, text, "matches") is expected, (pattern, text)


@pytest.mark.parametrize("pattern", PATTERNS)
def test_not_matches_agrees_with_fnmatchcase(pattern: str) -> None:
    for text in TEXTS:
        expected = not fnmatchcase(text, pattern)
        assert _fires(pattern, text, "not matches") is expected, (pattern, text)
