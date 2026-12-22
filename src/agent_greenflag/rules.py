"""Parser for the `.dw` rule subset: permit and forbid rules that look back over session history.

One rule per line. Blank lines and lines whose first character is `#` are skipped.

    file       := [version] rule*
    version    := "version" digits   (ASCII digits, no leading zero: "1", not "01")
    rule       := effect rule_id "on" tool ["when" condition ("and" condition)*] ["say" string]
    effect     := "permit" | "forbid"
    condition  := "seen" tool [where] [within]
                | "unseen" tool [where] [within]
                | "count" tool [where] comparison integer [within]
                | "sum" tool "." field [where] ["+" "call." name] comparison number [within]
                | "call." name operator value
    within     := "within" digits unit   (no space between the digits and the unit)
    unit       := "s" | "m" | "h" | "d"
    where      := "where" test ("and" test)*
    test       := ("arg." name | "result." name) operator value
    operator   := comparison | "matches" | "not" "matches"
    comparison := "==" | "!=" | "<" | "<=" | ">" | ">="
    value      := "call." name | string | number | "true" | "false"

Names are letters, digits, underscores, dots and hyphens. Strings are double-quoted, with no
escapes. "matches" takes a glob pattern (`*` and `?`), compared with fnmatchcase. "not matches"
is its negation for strings; the pattern rules are the same.

A file may declare its rule-language version in one `version N` line before its first rule.
Blank lines and comments may come before that line. A file with no declaration is version 1.
The number must be ASCII digits with no leading zero: `version 01` and `version 1.5` are refused
as malformed. Versions 1 and 2 are supported. A declaration after the first rule, a repeated
declaration, a malformed number, and any other number raise RuleSyntaxError.

Version 2 adds one thing: a trailing `within N<unit>` on seen, unseen, count and sum, which
limits the look-back to earlier events at most N seconds, minutes, hours or days before the call
(inclusive). N is at least 1 and the window at most 366 days. `within` in a version 1 file raises
RuleSyntaxError saying it needs version 2, so a version 1 file means what it always meant. The
parser stores the window in seconds; the engine decides what an event's time is.

`say` gives the denial reason a template. The parser keeps it as written, and the engine fills in
`{call.<arg>}` (an argument of the call being decided) and `{seen.<arg>}` (an argument of the
earliest earlier event that satisfied the rule's first positive `seen` condition). Any other
brace text stays literal. The engine, not the parser, does the filling.

Meaning is the engine's job (T4). The parser records each effect and condition and does not
evaluate them. Look-back conditions range over earlier events of the same session: `arg.name`
is an earlier call's argument, `result.name` is that call's result, and `call.name` is the call
being decided. `seen` and `unseen` ask whether an earlier event with that tool passes every test
of its where clause. `count` and `sum` aggregate over those same events.

Errors raise RuleSyntaxError, which names the source and the 1-based line.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal, NoReturn, TypeAlias

from agent_greenflag.model import TERMINAL

Scalar: TypeAlias = str | int | float | bool
FieldSource: TypeAlias = Literal["arg", "result", "outcome"]
MAX_PATTERN_CHARS = 512
MAX_NUMBER_DIGITS = 30
SUPPORTED_RULE_VERSIONS = ("1", "2")
WINDOW_RULE_VERSION = 2
MAX_WINDOW_SECONDS = 366 * 86_400
_UNIT_SECONDS: dict[str, int] = {"s": 1, "m": 60, "h": 3_600, "d": 86_400}
_DURATION = re.compile(r"([0-9]+)([smhd])")
_VERSION_KEYWORD = "version"
_VERSION_NUMBER = re.compile(r"0|[1-9][0-9]*")


class RuleSyntaxError(ValueError):
    """A rule line that does not parse, or a repeated rule id. Names the source and line."""

    def __init__(self, source: str, line: int, message: str) -> None:
        super().__init__(f"{source}:{line}: {message}")
        self.source = source
        self.line = line
        self.message = message


class Effect(StrEnum):
    PERMIT = "permit"
    FORBID = "forbid"


class Op(StrEnum):
    EQ = "=="
    NE = "!="
    LT = "<"
    LE = "<="
    GT = ">"
    GE = ">="
    MATCHES = "matches"
    NOT_MATCHES = "not matches"


@dataclass(frozen=True, slots=True)
class CallRef:
    """The argument `name` of the call being decided: call.<name>."""

    name: str


@dataclass(frozen=True, slots=True)
class Field:
    """An argument or result of an earlier event: arg.<name> or result.<name>."""

    source: FieldSource
    name: str


@dataclass(frozen=True, slots=True)
class FieldTest:
    """One where-clause test on an earlier event."""

    field: Field
    op: Op
    value: Scalar | CallRef


@dataclass(frozen=True, slots=True)
class Seen:
    """True when some earlier event with this tool passes every test.

    `expected` is False for unseen. `window`, when set, is the look-back in seconds (`within`).
    """

    tool: str
    tests: tuple[FieldTest, ...]
    expected: bool
    window: int | None = None


@dataclass(frozen=True, slots=True)
class Count:
    """Compares how many earlier events with this tool pass every test."""

    tool: str
    tests: tuple[FieldTest, ...]
    op: Op
    bound: int
    window: int | None = None


@dataclass(frozen=True, slots=True)
class Sum:
    """Compares the total of an earlier argument over matching events, plus the call's own
    argument `plus_call` when given."""

    tool: str
    field: str
    tests: tuple[FieldTest, ...]
    plus_call: str | None
    op: Op
    bound: int | float
    window: int | None = None


@dataclass(frozen=True, slots=True)
class CallTest:
    """Compares an argument of the call being decided: call.<name> <op> <value>."""

    name: str
    op: Op
    value: Scalar | CallRef


Condition: TypeAlias = Seen | Count | Sum | CallTest


def rule_id_key(rule_id: str) -> str:
    """The form in which rule ids are compared: ids that differ only in case are the same id."""
    return rule_id.casefold()


@dataclass(frozen=True, slots=True)
class Rule:
    rule_id: str
    effect: Effect
    tool: str
    conditions: tuple[Condition, ...]
    line: int
    say: str | None = None


@dataclass(frozen=True, slots=True)
class _Token:
    kind: str
    text: str


_EFFECTS: dict[str, Effect] = {"permit": Effect.PERMIT, "forbid": Effect.FORBID}
_OPERATORS: dict[str, Op] = {op.value: op for op in Op}
_COMPARISON_OPS: frozenset[Op] = frozenset({Op.EQ, Op.NE, Op.LT, Op.LE, Op.GT, Op.GE})
_ALL_OPS: frozenset[Op] = frozenset(Op)
_PATTERN_OPS: frozenset[Op] = frozenset({Op.MATCHES, Op.NOT_MATCHES})
_FIELD_SOURCES: dict[str, FieldSource] = {"arg": "arg", "result": "result", "outcome": "outcome"}
_CONDITION_WORDS = frozenset({"seen", "unseen", "count", "sum"})
_TOKEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("string", re.compile(r'"[^"]*"')),
    ("duration", re.compile(r"[0-9]+[smhd](?![\w.\-])")),
    ("number", re.compile(r"-?[0-9]+(?:\.[0-9]+)?")),
    ("op", re.compile(r"==|!=|<=|>=|<|>|\+")),
    ("word", re.compile(r"[A-Za-z_][\w.\-]*")),
)


def parse_rules(text: str, source: str = "<rules>") -> tuple[Rule, ...]:
    """Parse every rule in text. Rule ids must be unique within the text."""
    rules: list[Rule] = []
    seen_ids: set[str] = set()
    for item in scan_rules(text, source):
        if isinstance(item, RuleSyntaxError):
            raise item
        if item.rule_id in seen_ids:
            raise RuleSyntaxError(source, item.line, f"duplicate rule id {item.rule_id!r}")
        seen_ids.add(item.rule_id)
        rules.append(item)
    return tuple(rules)


def scan_rules(text: str, source: str = "<rules>") -> Iterator[Rule | RuleSyntaxError]:
    """Parse text line by line, yielding each rule or the error of each line that does not parse.

    parse_rules raises the first error this yields, so both read the language the same way. A
    line that does not parse leaves the lines after it unaffected, except a bad version
    declaration: every later line's meaning depends on the version, so scanning stops there.
    Duplicate ids are not checked here; parse_rules and the callers decide how to compare them.
    """
    parsed_any = False
    declared = False
    version = 1
    for line_no, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.split()[0] == _VERSION_KEYWORD:
            try:
                if parsed_any:
                    raise RuleSyntaxError(
                        source, line_no, "version declaration must come before the first rule"
                    )
                if declared:
                    raise RuleSyntaxError(source, line_no, "duplicate version declaration")
                version = _check_version(stripped, source, line_no)
            except RuleSyntaxError as err:
                yield err
                return
            declared = True
            continue
        parsed_any = True
        try:
            tokens = _tokenize(stripped, source, line_no)
            windows = version >= WINDOW_RULE_VERSION
            yield _LineParser(tokens, source, line_no, windows=windows).parse_rule()
        except RuleSyntaxError as err:
            yield err


def parse_never(text: str, source: str, line: int) -> tuple[str, tuple[Condition, ...]]:
    """Parse a property's `never:` clause: `<tool> [when condition (and condition)*]`.

    Returns the tool name and its conditions, using the same grammar as a rule's `on` clause.
    A property may use `within`: properties.yaml has its own schema version.
    """
    tokens = _tokenize(text, source, line)
    return _LineParser(tokens, source, line, windows=True).parse_never()


def parse_result_fact(text: str, source: str, line: int) -> FieldTest:
    """Parse one tools.yaml `ensures` fact: `result.<field> <operator> <value>`.

    The value is a literal or `call.<arg>`; the test grammar is the where-clause one.
    """
    return _LineParser(_tokenize(text, source, line), source, line).parse_result_fact()


def _check_version(stripped: str, source: str, line: int) -> int:
    """The declared version. Refuses a malformed line, or one naming an unsupported version.

    The number must be canonical ASCII digits (no leading zero). It is compared as text and never
    converted to int, so an enormous number is refused with file and line, not a ValueError.
    """
    parts = stripped.split()
    if len(parts) != 2 or _VERSION_NUMBER.fullmatch(parts[1]) is None:
        raise RuleSyntaxError(
            source, line, f"expected 'version' followed by a whole number, got {stripped!r}"
        )
    if parts[1] not in SUPPORTED_RULE_VERSIONS:
        raise RuleSyntaxError(source, line, f"unsupported rule file version {parts[1]}")
    return int(parts[1])


def load_rules(path: Path) -> tuple[Rule, ...]:
    """Read and parse a `.dw` file. Errors name the path and the line."""
    return parse_rules(path.read_text(encoding="utf-8"), source=str(path))


def _tokenize(text: str, source: str, line: int) -> tuple[_Token, ...]:
    if "".join(text.splitlines()) != text:
        raise RuleSyntaxError(source, line, "a clause must be on one line")
    tokens: list[_Token] = []
    pos = 0
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue
        for kind, pattern in _TOKEN_PATTERNS:
            match = pattern.match(text, pos)
            if match is not None:
                tokens.append(_Token(kind, match.group()))
                pos = match.end()
                break
        else:
            raise RuleSyntaxError(source, line, f"unexpected character {text[pos]!r}")
    return tuple(tokens)


def _shorten(text: str, limit: int = 20) -> str:
    return repr(text if len(text) <= limit else text[:limit] + "...")


def _starts_condition(token: _Token) -> bool:
    return token.text in _CONDITION_WORDS or token.text.startswith("call.")


class _LineParser:
    """Recursive-descent parser over the tokens of one rule line."""

    def __init__(
        self, tokens: tuple[_Token, ...], source: str, line: int, *, windows: bool = False
    ) -> None:
        self._tokens = tokens
        self._windows = windows
        self._pos = 0
        self._source = source
        self._line = line

    def parse_rule(self) -> Rule:
        head = self._take("'permit' or 'forbid'")
        effect = _EFFECTS.get(head.text)
        if effect is None:
            self._fail(f"unknown keyword {head.text!r}: expected 'permit' or 'forbid'")
        rule_id = self._take_word("rule id")
        self._expect("on", f"rule id {rule_id!r}")
        tool, conditions = self._tool_clause(stop="say")
        say: str | None = None
        if self._peek_text() == "say":
            self._pos += 1
            say = self._say_template()
        self._expect_end("the rule")
        return Rule(
            rule_id=rule_id,
            effect=effect,
            tool=tool,
            conditions=conditions,
            line=self._line,
            say=say,
        )

    def parse_never(self) -> tuple[str, tuple[Condition, ...]]:
        tool, conditions = self._tool_clause(stop=None)
        self._expect_end("the clause")
        return tool, conditions

    def _tool_clause(self, stop: str | None) -> tuple[str, tuple[Condition, ...]]:
        """`<tool> [when condition (and condition)*]`, ending at `stop` or the end of the line."""
        tool = self._take_word("tool name")
        if self._peek() is None or self._peek_text() == stop:
            return tool, ()
        self._expect("when", f"tool {tool!r}")
        return tool, self._conditions()

    def parse_result_fact(self) -> FieldTest:
        test = self._field_test()
        if test.field.source != "result":
            got = f"{test.field.source}.{test.field.name}"
            self._fail(f"expected result.<name> before the operator, got {got}")
        self._expect_end("the fact")
        return test

    def _expect_end(self, what: str) -> None:
        trailing = self._peek()
        if trailing is not None:
            self._fail(f"unexpected {trailing.text!r} after {what}")

    def _say_template(self) -> str:
        token = self._take("quoted template after 'say'")
        if token.kind != "string":
            self._fail(f"expected a quoted template after 'say', got {token.text!r}")
        return token.text[1:-1]

    def _conditions(self) -> tuple[Condition, ...]:
        conditions = [self._condition()]
        while self._peek_text() == "and":
            self._pos += 1
            conditions.append(self._condition())
        return tuple(conditions)

    def _condition(self) -> Condition:
        head = self._take("condition")
        if head.text in ("seen", "unseen"):
            tool = self._take_word("tool name")
            tests = self._where()
            return Seen(tool, tests, head.text == "seen", self._within())
        if head.text == "count":
            tool = self._take_word("tool name")
            tests = self._where()
            op = self._operator(_COMPARISON_OPS)
            bound = self._number("count bound")
            if isinstance(bound, float):
                self._fail(f"count compares to a whole number, got {bound}")
            return Count(tool, tests, op, bound, self._within())
        if head.text == "sum":
            target = self._take_word("tool.field after 'sum'")
            tool, dot, field = target.partition(".")
            if not dot or not tool or not field or "." in field:
                self._fail(f"expected tool.field after 'sum', got {target!r}")
            tests = self._where()
            plus_call: str | None = None
            if self._peek_text() == "+":
                self._pos += 1
                plus_call = self._call_name(self._take("call.<name> after '+'"))
            op = self._operator(_COMPARISON_OPS)
            bound = self._number("sum bound")
            return Sum(tool, field, tests, plus_call, op, bound, self._within())
        if head.kind == "word" and head.text.startswith("call."):
            name = self._call_name(head)
            op = self._operator(_ALL_OPS)
            return CallTest(name=name, op=op, value=self._value(op))
        return self._fail(
            f"unknown condition {head.text!r}: expected seen, unseen, count, sum or call.<arg>"
        )

    def _within(self) -> int | None:
        """An optional trailing `within N<unit>`, in seconds. Only a version 2 file may use it."""
        if self._peek_text() != "within":
            return None
        if not self._windows:
            self._fail("'within' needs version 2: add 'version 2' before the first rule")
        self._pos += 1
        token = self._take("window after 'within', such as 1h")
        match = _DURATION.fullmatch(token.text) if token.kind == "duration" else None
        if match is None:
            self._fail(
                f"expected a window such as 30m, 1h or 7d after 'within', got {token.text!r}"
            )
        digits, unit = match.groups()
        if len(digits) > MAX_NUMBER_DIGITS:
            self._fail(f"window {_shorten(token.text)} is too large")
        seconds = int(digits) * _UNIT_SECONDS[unit]
        if seconds < 1:
            self._fail(f"window {token.text!r} must be at least 1{unit}")
        if seconds > MAX_WINDOW_SECONDS:
            self._fail(f"window {token.text!r} is over the limit of 366d")
        return seconds

    def _where(self) -> tuple[FieldTest, ...]:
        if self._peek_text() != "where":
            return ()
        self._pos += 1
        tests = [self._field_test()]
        while self._where_continues():
            self._pos += 1
            tests.append(self._field_test())
        return tuple(tests)

    def _where_continues(self) -> bool:
        # An "and" followed by a new condition ends the where clause; the caller takes that "and".
        if self._peek_text() != "and":
            return False
        following = self._tokens[self._pos + 1] if self._pos + 1 < len(self._tokens) else None
        return following is None or not _starts_condition(following)

    def _field_test(self) -> FieldTest:
        left = self._take("test")
        prefix, _, name = left.text.partition(".")
        origin = _FIELD_SOURCES.get(prefix) if left.kind == "word" else None
        if origin is None or not name:
            self._fail(
                f"expected arg.<name> or result.<name> before the operator, got {left.text!r}"
            )
        op = self._operator(_ALL_OPS)
        value = self._value(op)
        if origin == "outcome":
            if op not in (Op.EQ, Op.NE):
                self._fail("outcome only supports == and !=")
            if name == "status":
                if not isinstance(value, str) or value not in TERMINAL | {"pending"}:
                    self._fail("expected a known outcome status")
            elif name != "completed" or not isinstance(value, bool):
                self._fail("use outcome.status or outcome.completed with a boolean")
        return FieldTest(field=Field(source=origin, name=name), op=op, value=value)

    def _value(self, op: Op) -> Scalar | CallRef:
        token = self._take("value")
        if token.kind == "word" and token.text.startswith("call."):
            return CallRef(self._call_name(token))
        value = self._literal(token)
        if op in _PATTERN_OPS:
            if not isinstance(value, str):
                self._fail(f"'{op.value}' needs a string pattern, got {token.text!r}")
            if len(value) > MAX_PATTERN_CHARS:
                self._fail(
                    f"'{op.value}' pattern is {len(value)} characters, over the limit of "
                    f"{MAX_PATTERN_CHARS}"
                )
        return value

    def _literal(self, token: _Token) -> Scalar:
        if token.kind == "string":
            return token.text[1:-1]
        if token.kind == "number":
            return self._to_number(token.text)
        if token.text in ("true", "false"):
            return token.text == "true"
        return self._fail(f"expected a string, number, true or false, got {token.text!r}")

    def _number(self, what: str) -> int | float:
        token = self._take(what)
        if token.kind != "number":
            self._fail(f"expected a number for {what}, got {token.text!r}")
        return self._to_number(token.text)

    def _to_number(self, text: str) -> int | float:
        digits = sum(char.isdigit() for char in text)
        if digits > MAX_NUMBER_DIGITS:
            self._fail(
                f"number {_shorten(text)} has {digits} digits, over the limit of "
                f"{MAX_NUMBER_DIGITS}"
            )
        number = float(text) if "." in text else int(text)
        if isinstance(number, float) and not math.isfinite(number):
            self._fail(f"number {_shorten(text)} is too large")
        return number

    def _operator(self, allowed: frozenset[Op]) -> Op:
        token = self._take("operator")
        text = token.text
        if text == "not":
            following = self._peek_text()
            if following is None:
                self._fail("missing 'matches' after 'not' at end of line")
            if following != "matches":
                self._fail(f"expected 'matches' after 'not', got {following!r}")
            self._pos += 1
            text = Op.NOT_MATCHES.value
        op = _OPERATORS.get(text)
        if op is None or op not in allowed:
            self._fail(f"expected an operator such as '==' or 'matches', got {text!r}")
        return op

    def _call_name(self, token: _Token) -> str:
        prefix, _, name = token.text.partition(".")
        if token.kind != "word" or prefix != "call" or not name:
            self._fail(f"expected call.<name>, got {token.text!r}")
        return name

    def _peek(self) -> _Token | None:
        return self._tokens[self._pos] if self._pos < len(self._tokens) else None

    def _peek_text(self) -> str | None:
        token = self._peek()
        return None if token is None else token.text

    def _take(self, what: str) -> _Token:
        token = self._peek()
        if token is None:
            self._fail(f"missing {what} at end of line")
        self._pos += 1
        return token

    def _take_word(self, what: str) -> str:
        token = self._take(what)
        if token.kind != "word":
            self._fail(f"expected {what}, got {token.text!r}")
        return token.text

    def _expect(self, word: str, after: str) -> None:
        token = self._peek()
        if token is None or token.text != word:
            self._fail(f"expected {word!r} after {after}")
        self._pos += 1

    def _fail(self, message: str) -> NoReturn:
        raise RuleSyntaxError(self._source, self._line, message)
