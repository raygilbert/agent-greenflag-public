"""Read and validate a policy test suite: a YAML file of scenarios for `greenflag test`.

A suite file:

    schema_version: 1
    tests:
      - name: Refund with matching acceptance
        history:
          - tool: terms_response
            args: {order: "1042"}
            result: {order: "1042", accepted: true}
            at: 2026-12-01T10:00:00Z
        call: {tool: refund, args: {order: "1042", amount: 50}, at: 2026-12-01T10:05:00Z}
        expect: {decision: allow}

The whole file is validated before anything runs. Every error is a SuiteError whose message is
`<file>:<line>: [scenario '<name>': ]<reason>`. Refused: unknown keys, duplicate keys at any
depth, duplicate scenario names in one file, a decision other than allow or deny, a rule on an
allow, a call with no tool or with args that are not a mapping, a time with no zone, times that
go backwards, a scenario where some steps have a time and others do not, YAML tags other than
plain strings, numbers, booleans and null, and merge keys.

The YAML is composed into nodes, never constructed into objects, so every error can name its
line and an alias cannot expand into a large value. A YAML timestamp in an argument or a result
stays the text written, since the rule engine compares only strings, numbers and booleans.

This is the one module of agent_greenflag.policy_tests that imports yaml
(tests/test_architecture.py). `greenflag test` loads it lazily, so cold start never pays for it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml

from agent_greenflag.model import TERMINAL
from agent_greenflag.timestamps import epoch_seconds
from agent_greenflag.workspace import SymlinkError, UnreadableFileError, open_regular_file

SCHEMA_VERSION = "1"
MAX_FILE_BYTES = 1024 * 1024
MAX_DEPTH = 64
NAME_LIMIT = 200

Decision = Literal["allow", "deny"]
DECISIONS: tuple[Decision, ...] = ("allow", "deny")

_TAG = "tag:yaml.org,2002:"
_STR = _TAG + "str"
_INT = _TAG + "int"
_FLOAT = _TAG + "float"
_BOOL = _TAG + "bool"
_NULL = _TAG + "null"
_TIMESTAMP = _TAG + "timestamp"
_MERGE = _TAG + "merge"
_CONSTRUCTOR = yaml.constructor.SafeConstructor()

_TOP_KEYS = frozenset({"schema_version", "tests"})
_CASE_KEYS = frozenset({"name", "history", "call", "expect"})
_HISTORY_KEYS = frozenset({"tool", "args", "result", "at", "outcome"})
_CALL_KEYS = frozenset({"tool", "args", "at"})
_EXPECT_KEYS = frozenset({"decision", "rule"})


class SuiteError(ValueError):
    """A suite file that cannot run. The message names the file, the line and the scenario."""


@dataclass(frozen=True)
class Step:
    """One call in a scenario: a setup step from history, or the target call.

    has_result is False when the step gave no `result` key. A setup step's result is attached
    to the history only after the rules allow the step.
    """

    tool: str
    args: Mapping[str, object]
    at: str | None
    line: int
    result: object = None
    has_result: bool = False
    outcome: str = "pending"


@dataclass(frozen=True)
class Expectation:
    decision: Decision
    rule: str | None


@dataclass(frozen=True)
class Case:
    """One scenario: setup steps in order, then the target call and what it must get."""

    name: str
    line: int
    history: tuple[Step, ...]
    call: Step
    expect: Expectation

    @property
    def steps(self) -> tuple[Step, ...]:
        return (*self.history, self.call)

    @property
    def timed(self) -> bool:
        return self.call.at is not None


@dataclass(frozen=True)
class Suite:
    """A validated suite file. source is the path as shown in messages and results."""

    source: str
    cases: tuple[Case, ...]


def load_suite(path: Path, source: str | None = None) -> Suite:
    """Read and validate one suite file. Raises only SuiteError."""
    shown = str(path) if source is None else source
    root = _compose(path, shown)
    return _Reader(shown).suite(root)


def _compose(path: Path, source: str) -> yaml.Node:
    try:
        data = open_regular_file(path, MAX_FILE_BYTES)
    except SymlinkError as err:
        raise SuiteError(f"{source}:1: refusing symlink") from err
    except UnreadableFileError as err:
        raise SuiteError(f"{source}:1: {err.reason}") from err
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as err:
        raise SuiteError(f"{source}:1: file is not valid UTF-8") from err
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except RecursionError as err:
        raise SuiteError(f"{source}:1: nesting too deep") from err
    except yaml.YAMLError as err:
        raise SuiteError(f"{source}:{_error_line(err)}: invalid YAML: {_brief(err)}") from err
    if root is None:
        raise SuiteError(f"{source}:1: empty file")
    return root


def _error_line(err: yaml.YAMLError) -> int:
    mark = getattr(err, "problem_mark", None)
    mark_line = getattr(mark, "line", None)
    return mark_line + 1 if isinstance(mark_line, int) else 1


def _brief(err: yaml.YAMLError) -> str:
    problem = getattr(err, "problem", None)
    return problem if isinstance(problem, str) else type(err).__name__


def _line(node: yaml.Node) -> int:
    return int(node.start_mark.line) + 1


def _shorten(text: str, limit: int = 40) -> str:
    return text if len(text) <= limit else text[:limit] + "..."


def _peek_name(node: yaml.Node) -> str | None:
    """The scenario's name when it is a plain string, so earlier errors can name the scenario."""
    if not isinstance(node, yaml.MappingNode):
        return None
    for key, value in node.value:
        if (
            isinstance(key, yaml.ScalarNode)
            and key.value == "name"
            and isinstance(value, yaml.ScalarNode)
            and value.tag == _STR
            and value.value.strip()
        ):
            return str(value.value)[:NAME_LIMIT]
    return None


class _Reader:
    """Turns composed nodes into a Suite. Every complaint names the file and the line."""

    def __init__(self, source: str) -> None:
        self._source = source
        self._scenario: str | None = None

    def fail(self, node: yaml.Node, reason: str) -> SuiteError:
        where = f"scenario {self._scenario!r}: " if self._scenario is not None else ""
        return SuiteError(f"{self._source}:{_line(node)}: {where}{reason}")

    def suite(self, root: yaml.Node) -> Suite:
        top = self.mapping(root, "the suite", _TOP_KEYS)
        version = top.get("schema_version")
        if version is None:
            raise self.fail(root, f"missing schema_version, expected {SCHEMA_VERSION}")
        if not (
            isinstance(version, yaml.ScalarNode)
            and version.tag == _INT
            and version.value == SCHEMA_VERSION
        ):
            raise self.fail(version, f"schema_version must be the integer {SCHEMA_VERSION}")
        tests = top.get("tests")
        if tests is None:
            raise self.fail(root, "missing tests")
        cases: list[Case] = []
        names: dict[str, int] = {}
        for node in self.sequence(tests, "tests"):
            case = self.case(node)
            if case.name in names:
                self._scenario = None
                raise self.fail(
                    node,
                    f"duplicate scenario name {_shorten(case.name)!r} "
                    f"(first at line {names[case.name]})",
                )
            names[case.name] = case.line
            cases.append(case)
        if not cases:
            raise self.fail(tests, "tests is empty")
        return Suite(source=self._source, cases=tuple(cases))

    def case(self, node: yaml.Node) -> Case:
        self._scenario = _peek_name(node)
        body = self.mapping(node, "a test", _CASE_KEYS)
        name_node = body.get("name")
        if name_node is None:
            raise self.fail(node, "a test needs a name")
        name = self.text(name_node, "name")
        if not name.strip():
            raise self.fail(name_node, "name must not be empty")
        if len(name) > NAME_LIMIT:
            raise self.fail(name_node, f"name is over {NAME_LIMIT} characters")
        self._scenario = name
        history_node = body.get("history")
        history = (
            ()
            if history_node is None
            else tuple(
                self.step(entry, f"history[{index}]", _HISTORY_KEYS)
                for index, entry in enumerate(self.sequence(history_node, "history"))
            )
        )
        call_node = body.get("call")
        if call_node is None:
            raise self.fail(node, "missing call")
        call = self.step(call_node, "call", _CALL_KEYS)
        expect_node = body.get("expect")
        if expect_node is None:
            raise self.fail(node, "missing expect")
        expect = self.expectation(expect_node)
        case = Case(name=name, line=_line(node), history=history, call=call, expect=expect)
        self.check_times(case, call_node)
        self._scenario = None
        return case

    def step(self, node: yaml.Node, what: str, allowed: frozenset[str]) -> Step:
        body = self.mapping(node, what, allowed)
        tool_node = body.get("tool")
        if tool_node is None:
            raise self.fail(node, f"{what} needs a tool")
        tool = self.text(tool_node, f"{what}.tool")
        if not tool.strip():
            raise self.fail(tool_node, f"{what}.tool must not be empty")
        args_node = body.get("args")
        args: Mapping[str, object] = {}
        if args_node is not None:
            value = self.value(args_node, 0)
            if not isinstance(value, dict):
                raise self.fail(args_node, f"{what}.args must be a mapping")
            args = value
        at_node = body.get("at")
        at = None if at_node is None else self.time(at_node, f"{what}.at")
        result_node = body.get("result")
        result = None if result_node is None else self.value(result_node, 0)
        status = "pending" if result_node is None else "succeeded"
        if "outcome" in body:
            status = self.text(body["outcome"], "outcome")
            if status not in TERMINAL:
                raise self.fail(body["outcome"], "expected a terminal outcome")
        return Step(
            outcome=status,
            tool=tool,
            args=args,
            at=at,
            line=_line(node),
            result=result,
            has_result=result_node is not None,
        )

    def expectation(self, node: yaml.Node) -> Expectation:
        body = self.mapping(node, "expect", _EXPECT_KEYS)
        decision_node = body.get("decision")
        if decision_node is None:
            raise self.fail(node, "expect needs a decision: allow or deny")
        decision = self.text(decision_node, "expect.decision")
        if decision not in DECISIONS:
            raise self.fail(
                decision_node,
                f"expect.decision must be allow or deny, got {_shorten(decision)!r}",
            )
        rule_node = body.get("rule")
        rule: str | None = None
        if rule_node is not None:
            rule = self.text(rule_node, "expect.rule")
            if decision == "allow":
                raise self.fail(rule_node, "expect.rule names a denying rule, so it needs deny")
            if not rule.strip():
                raise self.fail(rule_node, "expect.rule must not be empty")
        return Expectation(decision="allow" if decision == "allow" else "deny", rule=rule)

    def time(self, node: yaml.Node, what: str) -> str:
        if not isinstance(node, yaml.ScalarNode) or node.tag not in (_STR, _TIMESTAMP):
            raise self.fail(node, f"{what} must be an ISO 8601 time with a zone")
        text = str(node.value)
        if epoch_seconds(text) is None:
            raise self.fail(
                node, f"{what} must be an ISO 8601 time with a zone, got {_shorten(text)!r}"
            )
        return text

    def check_times(self, case: Case, call_node: yaml.Node) -> None:
        """Either every step has a time or none does, and times never go backwards."""
        steps = case.steps
        timed = [step for step in steps if step.at is not None]
        if timed and len(timed) != len(steps):
            missing = next(step for step in steps if step.at is None)
            raise SuiteError(
                f"{self._source}:{missing.line}: scenario {case.name!r}: "
                "some steps have a time and this one does not. Give every step a time, or none."
            )
        previous: int | None = None
        for step in timed:
            seconds = epoch_seconds(step.at or "")
            if seconds is None:
                raise self.fail(call_node, "unreadable time")
            if previous is not None and seconds < previous:
                raise SuiteError(
                    f"{self._source}:{step.line}: scenario {case.name!r}: "
                    "time goes backwards. Steps run in the order written, so their times "
                    "must not decrease."
                )
            previous = seconds

    def mapping(self, node: yaml.Node, what: str, allowed: frozenset[str]) -> dict[str, yaml.Node]:
        if not isinstance(node, yaml.MappingNode):
            raise self.fail(node, f"{what} must be a mapping")
        entries: dict[str, yaml.Node] = {}
        for key, value in node.value:
            text = self.key(key)
            if text in entries:
                raise self.fail(key, f"duplicate key {_shorten(text)!r} in {what}")
            if text not in allowed:
                known = ", ".join(sorted(allowed))
                raise self.fail(key, f"unknown key {_shorten(text)!r} in {what} (allowed: {known})")
            entries[text] = value
        return entries

    def sequence(self, node: yaml.Node, what: str) -> list[yaml.Node]:
        if not isinstance(node, yaml.SequenceNode):
            raise self.fail(node, f"{what} must be a list")
        return list(node.value)

    def text(self, node: yaml.Node, what: str) -> str:
        if not isinstance(node, yaml.ScalarNode) or node.tag != _STR:
            raise self.fail(node, f"{what} must be a string")
        return str(node.value)

    def key(self, node: yaml.Node) -> str:
        if isinstance(node, yaml.ScalarNode) and node.tag == _MERGE:
            raise self.fail(node, "merge keys (<<) are not supported")
        if not isinstance(node, yaml.ScalarNode) or node.tag != _STR:
            raise self.fail(node, "keys must be strings")
        return str(node.value)

    def value(self, node: yaml.Node, depth: int) -> object:
        """A plain value: string, number, boolean, null, list or string-keyed mapping."""
        if depth > MAX_DEPTH:
            raise self.fail(node, "nesting too deep")
        if isinstance(node, yaml.MappingNode):
            entries: dict[str, object] = {}
            for key, child in node.value:
                text = self.key(key)
                if text in entries:
                    raise self.fail(key, f"duplicate key {_shorten(text)!r}")
                entries[text] = self.value(child, depth + 1)
            return entries
        if isinstance(node, yaml.SequenceNode):
            return [self.value(child, depth + 1) for child in node.value]
        if isinstance(node, yaml.ScalarNode):
            return self.scalar(node)
        raise self.fail(node, "unsupported YAML node")

    def scalar(self, node: yaml.ScalarNode) -> object:
        tag = node.tag
        text = str(node.value)
        if tag in (_STR, _TIMESTAMP):
            return text
        if tag == _NULL:
            return None
        if tag == _INT:
            return _CONSTRUCTOR.construct_yaml_int(node)
        if tag == _FLOAT:
            return _CONSTRUCTOR.construct_yaml_float(node)
        if tag == _BOOL:
            return _CONSTRUCTOR.construct_yaml_bool(node)
        raise self.fail(node, f"unsupported value tag {_shorten(tag)!r}")
