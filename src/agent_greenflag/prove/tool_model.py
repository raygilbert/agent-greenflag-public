"""The tools.yaml model: which tools exist, their argument and result types, and result facts.

Only schema_version 2 is read. Every failure raises ToolModelError with a message of the form
`<path>:<line>: <reason>`; no other exception escapes load_tools. The YAML is composed into
nodes (never constructed into Python objects), so aliases cost nothing and every error can name
the line of the node at fault.

A field name may have dots, such as `details.kind`, to model a value nested inside an argument
or result: the engine reads `arg.details.kind` by walking `details` and then `kind`. Each part
follows the plain field-name rule, and a name may not also be the start of another (`details`
beside `details.kind`), because one value cannot be both a leaf and a mapping.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType

import yaml

from agent_greenflag.engine.builtin import comparable
from agent_greenflag.prove.properties import Property
from agent_greenflag.prove.yaml_nodes import (
    NodeReader,
    compose_file,
    shorten,
)
from agent_greenflag.prove.yaml_nodes import line as line_of
from agent_greenflag.rules import (
    CallRef,
    CallTest,
    Condition,
    Count,
    FieldTest,
    Op,
    Rule,
    RuleSyntaxError,
    Scalar,
    Seen,
    Sum,
    parse_result_fact,
)

_TOOL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
_FIELD_PART = r"[A-Za-z_][A-Za-z0-9_]{0,63}"
_FIELD_NAME = re.compile(rf"{_FIELD_PART}(?:\.{_FIELD_PART}){{0,7}}")
_TOP_KEYS = frozenset({"schema_version", "tools"})
_TOOL_KEYS = frozenset({"name", "args", "result", "ensures"})


class ToolModelError(Exception):
    """tools.yaml cannot be loaded. The message is `<path>:<line>: <reason>`."""


class FieldType(StrEnum):
    STRING = "string"
    INTEGER = "integer"
    NUMBER = "number"
    BOOLEAN = "boolean"


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """One modeled tool: argument types, result types and facts every result satisfies."""

    name: str
    args: Mapping[str, FieldType]
    result: Mapping[str, FieldType]
    ensures: tuple[FieldTest, ...]


@dataclass(frozen=True, slots=True)
class ToolModel:
    """The modeled tools, in file order."""

    tools: tuple[ToolSpec, ...]

    def lookup(self, name: str) -> ToolSpec | None:
        """Return the tool called name, or None when tools.yaml does not model it."""
        for tool in self.tools:
            if tool.name == name:
                return tool
        return None


def load_tools(path: Path) -> ToolModel:
    """Read and validate a schema_version 2 tools.yaml. Raises ToolModelError, nothing else."""
    root = compose_file(path, ToolModelError)
    return _Parser(str(path)).model(root)


class _Parser(NodeReader):
    def __init__(self, source: str) -> None:
        super().__init__(source, ToolModelError)

    def model(self, root: yaml.Node) -> ToolModel:
        top = self.mapping(root, "the top level")
        self.check_version(top, root)
        self.known_keys(top, _TOP_KEYS, "top level")
        tools_node = top.get("tools")
        if tools_node is None:
            raise self.fail(line_of(root), "missing 'tools'")
        specs: list[ToolSpec] = []
        seen: dict[str, int] = {}
        for item in self.sequence(tools_node, "tools"):
            spec = self._tool(item)
            if spec.name in seen:
                raise self.fail(
                    line_of(item), f"duplicate tool {spec.name!r} (first at line {seen[spec.name]})"
                )
            seen[spec.name] = line_of(item)
            specs.append(spec)
        return ToolModel(tuple(specs))

    def _tool(self, node: yaml.Node) -> ToolSpec:
        body = self.mapping(node, "a tool")
        self.known_keys(body, _TOOL_KEYS, "tool")
        name_node = body.get("name")
        if name_node is None:
            raise self.fail(line_of(node), "tool is missing 'name'")
        name = self.text(name_node, "tool name")
        if not _TOOL_NAME.fullmatch(name):
            raise self.fail(line_of(name_node), f"bad tool name {shorten(name)!r}")
        args = self._typed_fields(body.get("args"), name, "args")
        result = self._typed_fields(body.get("result"), name, "result")
        ensures = self._ensures(body.get("ensures"), name, args, result)
        return ToolSpec(name, args, result, ensures)

    def _typed_fields(self, node: yaml.Node | None, tool: str, key: str) -> Mapping[str, FieldType]:
        fields: dict[str, FieldType] = {}
        if node is None:
            return MappingProxyType(fields)
        for key_node, value_node in self.pairs(node, f"{key} of tool {tool!r}"):
            field = self.text(key_node, "field name")
            if not _FIELD_NAME.fullmatch(field):
                raise self.fail(line_of(key_node), f"bad field name {shorten(field)!r} in {tool!r}")
            if field in fields:
                raise self.fail(
                    line_of(key_node), f"duplicate field {field!r} in {key} of {tool!r}"
                )
            clash = next(
                (other for other in fields if _nests(other, field) or _nests(field, other)), None
            )
            if clash is not None:
                raise self.fail(
                    line_of(key_node),
                    f"field {field!r} and field {clash!r} in {key} of {tool!r} cannot both be "
                    "declared: one would be a value and a mapping at once",
                )
            type_name = self.text(value_node, f"type of {field!r}")
            try:
                fields[field] = FieldType(type_name)
            except ValueError:
                raise self.fail(
                    line_of(value_node),
                    f"unknown type {shorten(type_name)!r} for {field!r} in {tool!r}; "
                    "use string, integer, number or boolean",
                ) from None
        return MappingProxyType(fields)

    def _ensures(
        self,
        node: yaml.Node | None,
        tool: str,
        args: Mapping[str, FieldType],
        result: Mapping[str, FieldType],
    ) -> tuple[FieldTest, ...]:
        if node is None:
            return ()
        tests: list[FieldTest] = []
        for item in self.sequence(node, f"ensures of tool {tool!r}"):
            line = line_of(item)
            text = self.text(item, "an ensures fact")
            try:
                test = parse_result_fact(text, self._source, line)
            except RuleSyntaxError as err:
                raise ToolModelError(str(err)) from err
            if test.field.name not in result:
                unknown = test.field.name
                raise self.fail(line, f"ensures names unknown result field {unknown!r} in {tool!r}")
            if isinstance(test.value, CallRef) and test.value.name not in args:
                raise self.fail(line, f"ensures names unknown arg {test.value.name!r} in {tool!r}")
            self._check_types(test, line, tool, args, result)
            tests.append(test)
        return tuple(tests)

    def _check_types(
        self,
        test: FieldTest,
        line: int,
        tool: str,
        args: Mapping[str, FieldType],
        result: Mapping[str, FieldType],
    ) -> None:
        field_type = result[test.field.name]
        value_type = (
            args[test.value.name] if isinstance(test.value, CallRef) else _literal_type(test.value)
        )
        if not comparable(field_type, test.op, value_type):
            raise self.fail(
                line,
                f"ensures compares result.{test.field.name} ({field_type}) {test.op} "
                f"{_article(value_type)} {value_type} value in {tool!r}; "
                "the engine would never hold it",
            )


def _nests(outer: str, inner: str) -> bool:
    """True when `inner` is a path inside `outer`, as `details.kind` is inside `details`."""
    return inner.startswith(outer + ".")


def _literal_type(value: Scalar) -> FieldType:
    if isinstance(value, bool):
        return FieldType.BOOLEAN
    if isinstance(value, int):
        return FieldType.INTEGER
    if isinstance(value, float):
        return FieldType.NUMBER
    return FieldType.STRING


def _article(word: str) -> str:
    return "an" if word[0] in "aeiou" else "a"


class ReferenceCheckError(Exception):
    """A rule or property names something tools.yaml does not declare. `<file>:<line>: <reason>`."""


class ProblemKind(StrEnum):
    """What a ReferenceProblem is about. Stable values: `greenflag lint` maps them to codes."""

    UNKNOWN_TOOL = "unknown-tool"
    UNKNOWN_FIELD = "unknown-field"
    INCOMPATIBLE_TYPES = "incompatible-types"
    NONNUMERIC_SUM = "nonnumeric-sum"
    PATTERN_FROM_CALL = "pattern-from-call"


@dataclass(frozen=True, slots=True)
class ReferenceProblem:
    """One misfit between a clause and tools.yaml.

    `reason` is the text check_references reports. For UNKNOWN_TOOL and UNKNOWN_FIELD, `name` is
    the undeclared name, `ref` how the clause wrote it (`call.amunt`, `result.ok`, `refund.amt`),
    `tool` the tool it was looked up on (empty for a tool), `declared` the names that would have
    fitted, and `elsewhere` the namespace (`arg` or `result`) of the same tool that does declare
    it, if any.
    """

    kind: ProblemKind
    reason: str
    name: str = ""
    ref: str = ""
    tool: str = ""
    declared: tuple[str, ...] = ()
    elsewhere: str = ""


@dataclass(frozen=True, slots=True)
class _Site:
    """Where a clause came from, for error messages."""

    path: Path
    line: int
    label: str

    def fail(self, reason: str) -> ReferenceCheckError:
        return ReferenceCheckError(f"{self.path}:{self.line}: {self.label}: {reason}")


def check_references(
    tools: ToolModel,
    rules: Sequence[Rule],
    properties: Sequence[Property],
    rules_path: Path,
    properties_path: Path,
) -> tuple[str, ...]:
    """Return the sorted tool names verified, or raise ReferenceCheckError on the first misfit.

    Each tool, call argument, earlier argument and result field a clause names must be declared,
    and each comparison must be one the engine can decide (`comparable`). Conditions carry no
    line of their own, so the error names the line of the rule or property entry.
    """
    verified: set[str] = set()
    for rule in rules:
        site = _Site(rules_path, rule.line, f"rule {rule.rule_id!r}")
        _raise_first(site, clause_problems(tools, rule.tool, rule.conditions))
        verified |= _tool_names(rule.tool, rule.conditions)
    for prop in properties:
        site = _Site(properties_path, prop.line, f"property {prop.id!r}")
        _raise_first(site, clause_problems(tools, prop.tool, prop.conditions))
        verified |= _tool_names(prop.tool, prop.conditions)
    return tuple(sorted(verified))


def _raise_first(site: _Site, problems: Sequence[ReferenceProblem]) -> None:
    if problems:
        raise site.fail(problems[0].reason)


def clause_problems(
    tools: ToolModel, tool: str, conditions: tuple[Condition, ...]
) -> tuple[ReferenceProblem, ...]:
    """Every misfit in one `<tool> when ...` clause, in the order check_references meets them.

    A part that names something undeclared is reported once and not checked further, so one
    typo gives one problem: an unknown earlier tool skips its tests, and an unknown call tool
    skips every check that needs the call's arguments.
    """
    problems: list[ReferenceProblem] = []
    call = tools.lookup(tool)
    if call is None:
        problems.append(_unknown_tool(tools, tool))
    for condition in conditions:
        match condition:
            case CallTest():
                if call is None:
                    continue
                if condition.name not in call.args:
                    problems.append(_unknown_field(call, "call", condition.name))
                    continue
                label = f"call.{condition.name}"
                left = call.args[condition.name]
                problems += _value_problems(call, label, left, condition.op, condition.value)
            case Seen() | Count():
                earlier = tools.lookup(condition.tool)
                if earlier is None:
                    problems.append(_unknown_tool(tools, condition.tool))
                    continue
                for test in condition.tests:
                    problems += _test_problems(call, earlier, test)
            case Sum():
                earlier = tools.lookup(condition.tool)
                if earlier is None:
                    problems.append(_unknown_tool(tools, condition.tool))
                    continue
                problems += _sum_problems(call, earlier, condition)
    return tuple(problems)


def _tool_names(tool: str, conditions: tuple[Condition, ...]) -> set[str]:
    names = {tool}
    for condition in conditions:
        if isinstance(condition, Seen | Count | Sum):
            names.add(condition.tool)
    return names


def _unknown_tool(tools: ToolModel, name: str) -> ReferenceProblem:
    return ReferenceProblem(
        ProblemKind.UNKNOWN_TOOL,
        f"names unknown tool {name!r}",
        name=name,
        ref=name,
        declared=tuple(spec.name for spec in tools.tools),
    )


def _unknown_field(spec: ToolSpec, where: str, name: str, ref: str = "") -> ReferenceProblem:
    """An undeclared name. `where` is `call` or `arg` (an argument) or `result` (a result field)."""
    namespace = spec.result if where == "result" else spec.args
    other = spec.args if where == "result" else spec.result
    kind = "result field" if where == "result" else "arg"
    return ReferenceProblem(
        ProblemKind.UNKNOWN_FIELD,
        f"names unknown {kind} {name!r} of tool {spec.name!r}",
        name=name,
        ref=ref or f"{where}.{name}",
        tool=spec.name,
        declared=tuple(namespace),
        elsewhere=("arg" if where == "result" else "result") if name in other else "",
    )


def _test_problems(
    call: ToolSpec | None, earlier: ToolSpec, test: FieldTest
) -> list[ReferenceProblem]:
    if test.field.source == "outcome":
        return []
    declared = earlier.args if test.field.source == "arg" else earlier.result
    if test.field.name not in declared:
        return [_unknown_field(earlier, test.field.source, test.field.name)]
    label = f"{test.field.source}.{test.field.name}"
    return _value_problems(call, label, declared[test.field.name], test.op, test.value)


def _sum_problems(
    call: ToolSpec | None, earlier: ToolSpec, condition: Sum
) -> list[ReferenceProblem]:
    problems: list[ReferenceProblem] = []
    if condition.field not in earlier.args:
        ref = f"{earlier.name}.{condition.field}"
        problems.append(_unknown_field(earlier, "arg", condition.field, ref))
    else:
        kind = earlier.args[condition.field]
        problems += _numeric_problems(f"{earlier.name}.{condition.field}", kind)
    for test in condition.tests:
        problems += _test_problems(call, earlier, test)
    if condition.plus_call is not None and call is not None:
        if condition.plus_call not in call.args:
            problems.append(_unknown_field(call, "call", condition.plus_call))
        else:
            what = f"call.{condition.plus_call}"
            problems += _numeric_problems(what, call.args[condition.plus_call])
    return problems


def _numeric_problems(what: str, kind: FieldType) -> list[ReferenceProblem]:
    if kind in (FieldType.INTEGER, FieldType.NUMBER):
        return []
    reason = f"sums {what} ({kind}), which is not a number"
    return [ReferenceProblem(ProblemKind.NONNUMERIC_SUM, reason, ref=what)]


def _value_problems(
    call: ToolSpec | None,
    left: str,
    left_type: FieldType,
    op: Op,
    value: Scalar | CallRef,
) -> list[ReferenceProblem]:
    if isinstance(value, CallRef):
        if call is None:
            return []
        if value.name not in call.args:
            return [_unknown_field(call, "call", value.name)]
        if op in (Op.MATCHES, Op.NOT_MATCHES):
            reason = (
                f"uses call.{value.name} as the pattern of {left} {op}; "
                "a pattern must be a string literal"
            )
            return [ReferenceProblem(ProblemKind.PATTERN_FROM_CALL, reason, ref=left)]
        right_type = call.args[value.name]
    else:
        right_type = _literal_type(value)
    if comparable(left_type, op, right_type):
        return []
    reason = (
        f"compares {left} ({left_type}) {op} {_article(right_type)} {right_type} value; "
        "the engine could never decide it"
    )
    return [ReferenceProblem(ProblemKind.INCOMPATIBLE_TYPES, reason, ref=left)]
