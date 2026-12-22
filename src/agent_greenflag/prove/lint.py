"""`greenflag lint`: find mistakes in the rules, tools.yaml and properties.yaml before a run.

`greenflag lint [--rules PATH] [--tools FILE] [--properties FILE] [--format human|json]
[--warnings-as-errors] [--deep [--depth N] [--timeout S]]`

The fast path reads the files with the production loaders (rules.scan_rules, the workspace rule
files, tool_model.load_tools, properties.load_properties) and the same reference and type checks
`check` runs (tool_model.clause_problems), but collects every finding instead of stopping at the
first. It never imports z3 and never runs an agent. `--deep` adds bounded solver questions
(prove.lint_deep, imported only then).

Each finding is a Diagnostic: a stable code, a severity, the file, the line when known, the rule
or property id, what is wrong and how to fix it. A file that does not parse gives its parse
errors and nothing that depends on them: a rule line that does not parse is not checked further,
and tools.yaml that does not load skips the reference checks (listed under `skipped`).

Codes (stable; a code is never reused for a different meaning):
    GF101 error    a rule line does not parse (including the version declaration)
    GF102 error    a rule file cannot be read (symlink, not a regular file, too big, not UTF-8)
    GF103 error    the rules path holds no rules
    GF104 error    a rule id is used twice, compared without case, across all rule files
    GF111 error    tools.yaml does not load
    GF112 error    properties.yaml does not load
    GF121 error    a clause names a tool tools.yaml does not declare
    GF122 error    a clause names an argument or result field the tool does not declare
    GF123 error    a clause names an argument as a result field, or a result field as an argument
    GF124 error    a comparison the engine can never decide, given the declared types
    GF125 error    sum adds up a field that is not a number
    GF126 error    a call argument used as a matches pattern (check refuses it)
    GF201 warning  the same condition, or the same where test, appears twice in one clause
    GF202 warning  two rules with different ids restrict the same tool under the same conditions
    GF203 warning  a permit rule: it parses but has no effect, only forbid rules deny
    GF204 warning  the gate accepts this construct but the prover refuses it (check gives up)
    GF301 warning  --deep: removing this forbid rule changes no decision within the depth
    GF302 warning  --deep: this forbid rule's tool has no allowed call within the depth, even
                   without the rule, so it can never fire
    GF303 info     --deep: a tool the rules restrict has no allowed call within the depth

An absent default tools.yaml or properties.yaml skips only the checks that need it, and says so.
A file named on the command line that does not exist is a configuration error, and so is a
missing tools.yaml with --deep.

Exit codes: 0 no errors (warnings and info allowed), 1 at least one error, or a warning with
--warnings-as-errors, 2 a configuration error, an internal failure, or --deep analysis that did
not finish (a timeout or a question the solver refuses). Exit 2 wins; every finding is still
printed. Nothing is ever written: lint does not rewrite its inputs.
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import NoReturn

from agent_greenflag.engine.builtin import clean_text
from agent_greenflag.prove.properties import PropertiesError, Property, load_properties
from agent_greenflag.prove.tool_model import (
    FieldType,
    ProblemKind,
    ReferenceProblem,
    ToolModel,
    ToolModelError,
    clause_problems,
    load_tools,
)
from agent_greenflag.rules import (
    CallRef,
    CallTest,
    Condition,
    Count,
    Effect,
    FieldTest,
    Op,
    Rule,
    RuleSyntaxError,
    Scalar,
    Seen,
    Sum,
    rule_id_key,
    scan_rules,
)
from agent_greenflag.workspace import (
    DEFAULT_RULES,
    RuleLoadError,
    read_rule_text,
    rule_files,
)

SCHEMA_VERSION = 1
DEFAULT_PROPERTIES = Path("properties.yaml")
DEFAULT_TOOLS = Path("tools.yaml")

CLEAN_EXIT = 0
FINDINGS_EXIT = 1
CONFIG_EXIT = 2

GRAMMAR_HINT = "see docs/RULES.md for the rule grammar"
_SUGGEST_CUTOFF = 0.75
_UNIT_SECONDS = (("d", 86_400), ("h", 3_600), ("m", 60), ("s", 1))
# Mirrors what prove.solver refuses (its module docstring): a fnmatch class or a backslash in a
# pattern, a backslash in a string literal, a character above U+2FFFF, a sum over a `number`.
# tests/test_lint.py asks the solver about each one, so this list cannot drift from it silently.
_MAX_ENCODABLE_CHAR = 0x2FFFF


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


CODES: dict[str, Severity] = {
    "GF101": Severity.ERROR,
    "GF102": Severity.ERROR,
    "GF103": Severity.ERROR,
    "GF104": Severity.ERROR,
    "GF111": Severity.ERROR,
    "GF112": Severity.ERROR,
    "GF121": Severity.ERROR,
    "GF122": Severity.ERROR,
    "GF123": Severity.ERROR,
    "GF124": Severity.ERROR,
    "GF125": Severity.ERROR,
    "GF126": Severity.ERROR,
    "GF201": Severity.WARNING,
    "GF202": Severity.WARNING,
    "GF203": Severity.WARNING,
    "GF204": Severity.WARNING,
    "GF301": Severity.WARNING,
    "GF302": Severity.WARNING,
    "GF303": Severity.INFO,
}

_PROBLEM_CODES: dict[ProblemKind, str] = {
    ProblemKind.UNKNOWN_TOOL: "GF121",
    ProblemKind.UNKNOWN_FIELD: "GF122",
    ProblemKind.INCOMPATIBLE_TYPES: "GF124",
    ProblemKind.NONNUMERIC_SUM: "GF125",
    ProblemKind.PATTERN_FROM_CALL: "GF126",
}


@dataclass(frozen=True, slots=True)
class Related:
    """Another place a finding involves, such as the first use of a duplicated id."""

    path: str
    line: int | None
    rule_id: str | None = None


@dataclass(frozen=True, slots=True)
class Diagnostic:
    code: str
    path: str
    line: int | None
    message: str
    fix: str
    rule_id: str | None = None
    property_id: str | None = None
    tool: str | None = None
    related: tuple[Related, ...] = ()

    @property
    def severity(self) -> Severity:
        return CODES[self.code]

    def sort_key(self) -> tuple[str, int, str, str]:
        return (self.path, self.line or 0, self.code, self.message)


@dataclass(frozen=True, slots=True)
class Skipped:
    """A check that did not run. `incomplete` marks one that was asked for (exit 2)."""

    check: str
    reason: str
    path: str | None = None
    subject: str | None = None
    incomplete: bool = False

    def sort_key(self) -> tuple[str, str, str, str]:
        return (self.check, self.path or "", self.subject or "", self.reason)


@dataclass(frozen=True, slots=True)
class DeepInfo:
    """What a --deep run was bounded by, printed with its findings."""

    depth: int
    timeout_s: float
    assumptions: tuple[str, ...]
    questions: int


@dataclass
class Report:
    diagnostics: list[Diagnostic] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    config_errors: list[str] = field(default_factory=list)
    deep: DeepInfo | None = None

    def count(self, severity: Severity) -> int:
        return sum(1 for item in self.diagnostics if item.severity is severity)

    def exit_code(self, warnings_as_errors: bool) -> int:
        if self.config_errors or any(item.incomplete for item in self.skipped):
            return CONFIG_EXIT
        if self.count(Severity.ERROR):
            return FINDINGS_EXIT
        if warnings_as_errors and self.count(Severity.WARNING):
            return FINDINGS_EXIT
        return CLEAN_EXIT


@dataclass(frozen=True, slots=True)
class PlacedRule:
    """A parsed rule and the file it came from."""

    path: Path
    rule: Rule


@dataclass
class FastResult:
    """The fast pass's report, plus what --deep needs: the rules, the model, and whether every
    rule file parsed and every rule's references checked."""

    report: Report
    rules: list[PlacedRule]
    tools: ToolModel | None
    rules_clean: bool


def lint(
    rules_path: Path,
    tools_path: Path,
    properties_path: Path,
    *,
    tools_explicit: bool = False,
    properties_explicit: bool = False,
    need_tools: bool = False,
) -> FastResult:
    """Run every fast check. Never raises for a problem in the inputs: each becomes a finding,
    a skipped check or a configuration error. `need_tools` makes a missing model a
    configuration error (--deep needs it)."""
    report = Report()
    placed, rules_clean = _lint_rules(rules_path, report)
    tools = _load_model(tools_path, tools_explicit or need_tools, report)
    properties = _load_props(properties_path, properties_explicit, report)
    before = len(report.diagnostics)
    _duplicate_ids(placed, report)
    rules_clean = rules_clean and len(report.diagnostics) == before
    _same_restrictions(placed, report)
    for item in placed:
        _rule_warnings(item, tools, report)
    for prop in properties or ():
        _repeated_conditions(
            prop.tool, prop.conditions, str(properties_path), prop.line, report, prop_id=prop.id
        )
    if tools is None:
        reason = (
            f"{tools_path} did not load"
            if _exists(tools_path)
            else f"{tools_path} not found; pass --tools FILE to check names and types"
        )
        report.skipped.append(Skipped("references", reason))
    else:
        before = len(report.diagnostics)
        for item in placed:
            _references(tools, tools_path, item, report)
        rules_clean = rules_clean and len(report.diagnostics) == before
        for prop in properties or ():
            _property_references(tools, tools_path, properties_path, prop, report)
    return FastResult(report, placed, tools, rules_clean)


def _exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _lint_rules(rules_path: Path, report: Report) -> tuple[list[PlacedRule], bool]:
    """Parse every rule file, collecting each line's error. Returns the rules and whether all
    files parsed cleanly."""
    if not _exists(rules_path):
        report.config_errors.append(
            f"{rules_path} not found. Run 'greenflag init refunds', 'coding' or 'oncall' here, "
            "or pass --rules PATH."
        )
        return [], False
    try:
        files = rule_files(rules_path)
    except RuleLoadError as err:
        _add(report, "GF103", str(rules_path), None, _after_colon(str(err)), _NO_RULES_FIX)
        return [], False
    placed: list[PlacedRule] = []
    clean = True
    for path in files:
        try:
            text = read_rule_text(path)
        except ValueError as err:
            _add(report, "GF102", str(path), None, _unreadable(str(err), path), _UNREADABLE_FIX)
            clean = False
            continue
        lines = text.splitlines()
        for item in scan_rules(text, str(path)):
            if isinstance(item, Rule):
                placed.append(PlacedRule(path, item))
                continue
            clean = False
            _add(report, "GF101", str(path), item.line, item.message, _syntax_fix(item))
            if _is_version_line(lines, item.line) and _has_rules_after(lines, item.line):
                report.skipped.append(
                    Skipped(
                        "rules",
                        f"lines after line {item.line} were not checked: their meaning depends "
                        "on the version declaration",
                        path=str(path),
                    )
                )
    if clean and not placed:
        _add(report, "GF103", str(rules_path), None, "no rules defined", _NO_RULES_FIX)
        clean = False
    return placed, clean


_NO_RULES_FIX = "add a forbid rule, or point --rules at the folder that holds your .dw files"
_UNREADABLE_FIX = "replace it with a plain UTF-8 text file of at most 1 MB"


def _after_colon(message: str) -> str:
    return message.removeprefix("cannot load rules: ")


def _unreadable(message: str, path: Path) -> str:
    return message.removeprefix(f"{path}: ")


def _syntax_fix(err: RuleSyntaxError) -> str:
    if "version" in err.message:
        return "put one 'version 1' or 'version 2' line before the first rule"
    return f"correct the rule line; {GRAMMAR_HINT}"


def _is_version_line(lines: Sequence[str], line: int) -> bool:
    words = lines[line - 1].split() if 0 < line <= len(lines) else []
    return bool(words) and words[0] == "version"


def _has_rules_after(lines: Sequence[str], line: int) -> bool:
    return any(text.strip() and not text.strip().startswith("#") for text in lines[line:])


def _load_model(path: Path, required: bool, report: Report) -> ToolModel | None:
    if not _exists(path):
        if required:
            report.config_errors.append(f"{path} not found. Pass --tools FILE.")
        return None
    try:
        return load_tools(path)
    except ToolModelError as err:
        line, reason = _located(str(err), path)
        _add(report, "GF111", str(path), line, reason, _yaml_fix("tools.yaml", "tools"))
        return None


def _load_props(path: Path, required: bool, report: Report) -> tuple[Property, ...] | None:
    if not _exists(path):
        if required:
            report.config_errors.append(f"{path} not found. Pass --properties FILE.")
        else:
            report.skipped.append(
                Skipped("properties", f"{path} not found; pass --properties FILE to check it")
            )
        return None
    try:
        return load_properties(path)
    except PropertiesError as err:
        line, reason = _located(str(err), path)
        _add(report, "GF112", str(path), line, reason, _yaml_fix("properties.yaml", "properties"))
        report.skipped.append(Skipped("property-references", f"{path} did not load"))
        return None


def _yaml_fix(name: str, key: str) -> str:
    return (
        f"correct the {name} entry at this line; the README section on properties.yaml and "
        f"tools.yaml shows the schema_version 2 layout of '{key}'"
    )


def _located(message: str, path: Path) -> tuple[int | None, str]:
    """Split a loader message `<path>:<line>: <reason>` into its line and reason."""
    prefix = f"{path}:"
    if message.startswith(prefix):
        number, sep, reason = message[len(prefix) :].partition(": ")
        if sep and number.isdigit():
            return int(number), reason
    return None, message


def _duplicate_ids(placed: Sequence[PlacedRule], report: Report) -> None:
    first: dict[str, PlacedRule] = {}
    for item in placed:
        key = rule_id_key(item.rule.rule_id)
        earlier = first.get(key)
        if earlier is None:
            first[key] = item
            continue
        _add(
            report,
            "GF104",
            str(item.path),
            item.rule.line,
            f"this id is already used by rule {earlier.rule.rule_id!r} at "
            f"{earlier.path}:{earlier.rule.line} (ids are compared without case)",
            "give one of the two rules a different id",
            rule_id=item.rule.rule_id,
            tool=item.rule.tool,
            related=(Related(str(earlier.path), earlier.rule.line, earlier.rule.rule_id),),
        )


def _references(tools: ToolModel, tools_path: Path, item: PlacedRule, report: Report) -> None:
    rule = item.rule
    for problem in clause_problems(tools, rule.tool, rule.conditions):
        _add_problem(
            report, problem, tools_path, str(item.path), rule.line, rule.tool, rule_id=rule.rule_id
        )


def _property_references(
    tools: ToolModel, tools_path: Path, properties_path: Path, prop: Property, report: Report
) -> None:
    for problem in clause_problems(tools, prop.tool, prop.conditions):
        _add_problem(
            report, problem, tools_path, str(properties_path), prop.line, prop.tool, prop_id=prop.id
        )


def _add_problem(
    report: Report,
    problem: ReferenceProblem,
    tools_path: Path,
    path: str,
    line: int,
    tool: str,
    *,
    rule_id: str | None = None,
    prop_id: str | None = None,
) -> None:
    code = _PROBLEM_CODES[problem.kind]
    message = problem.reason
    fix = ""
    match problem.kind:
        case ProblemKind.UNKNOWN_TOOL:
            message = f"names tool {problem.name!r}, which {tools_path} does not declare"
            fix = _suggestion(problem, problem.name) or (
                f"declare {problem.name!r} in {tools_path}, or correct the tool name"
            )
        case ProblemKind.UNKNOWN_FIELD:
            code, message, fix = _unknown_field(problem, tools_path)
        case ProblemKind.INCOMPATIBLE_TYPES:
            fix = (
                f"compare {problem.ref} with a value of its declared type, or correct its type "
                f"in {tools_path}"
            )
        case ProblemKind.NONNUMERIC_SUM:
            fix = f"sum an integer or number argument, or declare {problem.ref} as one"
        case ProblemKind.PATTERN_FROM_CALL:
            fix = "use a quoted pattern, or == to compare with the call's argument"
    _add(report, code, path, line, message, fix, rule_id=rule_id, property_id=prop_id, tool=tool)


def _unknown_field(problem: ReferenceProblem, tools_path: Path) -> tuple[str, str, str]:
    is_result = problem.ref.startswith("result.")
    kind = "result field" if is_result else "argument"
    message = f"{problem.ref} names {kind} {problem.name!r}, which tool {problem.tool!r} does not "
    message += "declare"
    if problem.elsewhere and problem.ref.startswith(("arg.", "result.")):
        other = "an argument" if problem.elsewhere == "arg" else "a result field"
        fix = f"{problem.name!r} is {other} of {problem.tool!r}: write {problem.elsewhere}."
        fix += problem.name
        return "GF123", message, fix
    if problem.elsewhere == "result":
        fix = (
            f"{problem.name!r} is a result field of {problem.tool!r}; only an earlier call's "
            f"result can be tested, as `seen {problem.tool} where result.{problem.name} ...`"
        )
        return "GF123", message, fix
    declare = "result" if is_result else "args"
    fallback = f"declare {problem.name!r} under {declare} of {problem.tool!r} in {tools_path}"
    return "GF122", message, _suggestion(problem, problem.name) or fallback


def _suggestion(problem: ReferenceProblem, name: str) -> str:
    """`did you mean X?` when exactly one declared name is close to `name`, else empty."""
    close = difflib.get_close_matches(name, problem.declared, n=2, cutoff=_SUGGEST_CUTOFF)
    folded = [declared for declared in problem.declared if declared.casefold() == name.casefold()]
    choice = folded if len(folded) == 1 else close
    if len(choice) != 1:
        return ""
    prefix = problem.ref[: len(problem.ref) - len(name)]
    return f"did you mean {prefix}{choice[0]}?"


def _rule_warnings(item: PlacedRule, tools: ToolModel | None, report: Report) -> None:
    rule = item.rule
    path = str(item.path)
    if rule.effect is Effect.PERMIT:
        _add(
            report,
            "GF203",
            path,
            rule.line,
            "a permit rule parses but has no effect: only forbid rules deny a call",
            "to allow more calls, narrow the forbid rule that denies them; then delete this rule",
            rule_id=rule.rule_id,
            tool=rule.tool,
        )
    _repeated_conditions(rule.tool, rule.conditions, path, rule.line, report, rule_id=rule.rule_id)
    for reason in _unsupported(rule.tool, rule.conditions, tools):
        _add(
            report,
            "GF204",
            path,
            rule.line,
            f"{reason}; the gate enforces it but `greenflag check` cannot prove anything about it",
            "rewrite it without that construct if this rule must be proved",
            rule_id=rule.rule_id,
            tool=rule.tool,
        )


def _repeated_conditions(
    tool: str,
    conditions: tuple[Condition, ...],
    path: str,
    line: int,
    report: Report,
    *,
    rule_id: str | None = None,
    prop_id: str | None = None,
) -> None:
    seen: set[Condition] = set()
    for condition in conditions:
        if condition in seen:
            _add(
                report,
                "GF201",
                path,
                line,
                f"condition `{condition_text(condition)}` appears twice",
                "delete the repeat, or change it to the condition you meant",
                rule_id=rule_id,
                property_id=prop_id,
                tool=tool,
            )
        seen.add(condition)
        tests = () if isinstance(condition, CallTest) else condition.tests
        for test in {test for test in tests if tests.count(test) > 1}:
            _add(
                report,
                "GF201",
                path,
                line,
                f"where test `{_test_text(test)}` appears twice in `{condition_text(condition)}`",
                "delete the repeat, or change it to the test you meant",
                rule_id=rule_id,
                property_id=prop_id,
                tool=tool,
            )


def _same_restrictions(placed: Sequence[PlacedRule], report: Report) -> None:
    first: dict[tuple[Effect, str, frozenset[Condition]], PlacedRule] = {}
    for item in placed:
        rule = item.rule
        key = (rule.effect, rule.tool, frozenset(rule.conditions))
        earlier = first.get(key)
        if earlier is None:
            first[key] = item
            continue
        if rule_id_key(earlier.rule.rule_id) == rule_id_key(rule.rule_id):
            continue  # GF104 already reports a reused id
        _add(
            report,
            "GF202",
            str(item.path),
            rule.line,
            f"restricts {rule.tool!r} under the same conditions as rule "
            f"{earlier.rule.rule_id!r} at {earlier.path}:{earlier.rule.line}",
            "delete one of the two, or change the conditions so they differ as intended",
            rule_id=rule.rule_id,
            tool=rule.tool,
            related=(Related(str(earlier.path), earlier.rule.line, earlier.rule.rule_id),),
        )


def _unsupported(
    tool: str, conditions: tuple[Condition, ...], tools: ToolModel | None
) -> list[str]:
    """What prove.solver would refuse in this clause, as short reasons."""
    reasons: list[str] = []
    call = tools.lookup(tool) if tools is not None else None
    for condition in conditions:
        if isinstance(condition, CallTest):
            reasons += _value_unsupported(f"call.{condition.name}", condition.op, condition.value)
            if tools is None and isinstance(condition.value, CallRef):
                reasons += _call_pattern(f"call.{condition.name}", condition.op, condition.value)
            continue
        for test in condition.tests:
            if test.field.source == "outcome":
                reasons.append("tool outcomes are not modeled")
            label = f"{test.field.source}.{test.field.name}"
            reasons += _value_unsupported(label, test.op, test.value)
            if tools is None and isinstance(test.value, CallRef):
                reasons += _call_pattern(label, test.op, test.value)
        if isinstance(condition, Sum) and tools is not None:
            earlier = tools.lookup(condition.tool)
            if earlier is not None and earlier.args.get(condition.field) is FieldType.NUMBER:
                reasons.append(f"sum {condition.tool}.{condition.field} adds up a number field")
            plus = condition.plus_call
            if call is not None and plus is not None and call.args.get(plus) is FieldType.NUMBER:
                reasons.append(f"sum adds call.{plus}, a number field")
    return reasons


def _value_unsupported(label: str, op: Op, value: Scalar | CallRef) -> list[str]:
    if not isinstance(value, str):
        return []
    reasons: list[str] = []
    if op in (Op.MATCHES, Op.NOT_MATCHES) and "[" in value:
        reasons.append(f"the pattern of {label} {op} has '[' (a character class)")
    if "\\" in value:
        reasons.append(f"the value compared with {label} has a backslash")
    if any(ord(char) > _MAX_ENCODABLE_CHAR for char in value):
        reasons.append(f"the value compared with {label} has a character above U+2FFFF")
    return reasons


def _call_pattern(label: str, op: Op, value: CallRef) -> list[str]:
    if op not in (Op.MATCHES, Op.NOT_MATCHES):
        return []
    return [f"the pattern of {label} {op} is call.{value.name}, not a quoted string"]


def _add(
    report: Report,
    code: str,
    path: str,
    line: int | None,
    message: str,
    fix: str,
    *,
    rule_id: str | None = None,
    property_id: str | None = None,
    tool: str | None = None,
    related: tuple[Related, ...] = (),
) -> None:
    report.diagnostics.append(
        Diagnostic(code, path, line, message, fix, rule_id, property_id, tool, related)
    )


def condition_text(condition: Condition) -> str:
    """A condition written back in rule syntax, for messages."""
    match condition:
        case CallTest():
            return f"call.{condition.name} {condition.op} {_value_text(condition.value)}"
        case Seen():
            head = "seen" if condition.expected else "unseen"
            body = f"{head} {condition.tool}{_where_text(condition.tests)}"
        case Count():
            body = f"count {condition.tool}{_where_text(condition.tests)} {condition.op} "
            body += str(condition.bound)
        case Sum():
            plus = f" + call.{condition.plus_call}" if condition.plus_call else ""
            body = f"sum {condition.tool}.{condition.field}{_where_text(condition.tests)}{plus} "
            body += f"{condition.op} {condition.bound}"
    return body + _within_text(condition.window)


def _where_text(tests: tuple[FieldTest, ...]) -> str:
    if not tests:
        return ""
    return " where " + " and ".join(_test_text(test) for test in tests)


def _test_text(test: FieldTest) -> str:
    return f"{test.field.source}.{test.field.name} {test.op} {_value_text(test.value)}"


def _value_text(value: Scalar | CallRef) -> str:
    if isinstance(value, CallRef):
        return f"call.{value.name}"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f'"{value}"'
    return str(value)


def _within_text(window: int | None) -> str:
    if window is None:
        return ""
    unit, size = next((unit, size) for unit, size in _UNIT_SECONDS if window % size == 0)
    return f" within {window // size}{unit}"


# --- the command ------------------------------------------------------------------------------


class _LintArgumentParser(argparse.ArgumentParser):
    """Reports a usage error as one line and exit 2, like the other commands."""

    def error(self, message: str) -> NoReturn:
        print(f"greenflag lint: {message}", file=sys.stderr)
        raise SystemExit(CONFIG_EXIT)


def _parser() -> argparse.ArgumentParser:
    parser = _LintArgumentParser(prog="greenflag lint", allow_abbrev=False, add_help=False)
    parser.add_argument("--rules", default=None)
    parser.add_argument("--tools", default=None)
    parser.add_argument("--properties", default=None)
    parser.add_argument("--format", choices=("human", "json"), default="human")
    parser.add_argument("--warnings-as-errors", action="store_true")
    parser.add_argument("--deep", action="store_true")
    parser.add_argument("--depth", default=None)
    parser.add_argument("--timeout", default=None)
    return parser


def run_lint(argv: Sequence[str]) -> int:
    """Run `greenflag lint` with the arguments after `lint`. Returns the process exit code."""
    try:
        options = _parser().parse_args(list(argv))
    except SystemExit:
        return CONFIG_EXIT
    report = Report()
    try:
        report = _run(options)
    except Exception as err:  # safety net: an internal failure must never read as clean
        report.config_errors.append(f"internal error {type(err).__name__}")
    _print(report, options.format, options.warnings_as_errors)
    return report.exit_code(options.warnings_as_errors)


def _run(options: argparse.Namespace) -> Report:
    if not options.deep and (options.depth is not None or options.timeout is not None):
        report = Report()
        report.config_errors.append("--depth and --timeout apply only with --deep")
        return report
    result = lint(
        Path(options.rules) if options.rules is not None else DEFAULT_RULES,
        Path(options.tools) if options.tools is not None else DEFAULT_TOOLS,
        Path(options.properties) if options.properties is not None else DEFAULT_PROPERTIES,
        tools_explicit=options.tools is not None,
        properties_explicit=options.properties is not None,
        need_tools=options.deep,
    )
    if options.deep:
        try:
            # Lazy: the deep path imports the solver (z3), which the fast path must never load.
            from agent_greenflag.prove.lint_deep import run_deep

            run_deep(result, options.depth, options.timeout)
        except Exception as err:  # keep the fast findings; an internal failure exits 2
            result.report.config_errors.append(f"--deep: internal error {type(err).__name__}")
    return result.report


def _print(report: Report, output: str, warnings_as_errors: bool) -> None:
    diagnostics = sorted(report.diagnostics, key=Diagnostic.sort_key)
    skipped = sorted(report.skipped, key=Skipped.sort_key)
    exit_code = report.exit_code(warnings_as_errors)
    if output == "json":
        print(json.dumps(_json(report, diagnostics, skipped, exit_code), indent=2))
    else:
        _print_human(report, diagnostics, skipped)
    for message in report.config_errors:
        print(f"greenflag lint: {clean_text(message)}", file=sys.stderr)


def _json(
    report: Report, diagnostics: list[Diagnostic], skipped: list[Skipped], exit_code: int
) -> dict[str, object]:
    deep = report.deep
    return {
        "schema_version": SCHEMA_VERSION,
        "diagnostics": [
            {
                "code": item.code,
                "severity": item.severity.value,
                "path": item.path,
                "line": item.line,
                "rule_id": item.rule_id,
                "property_id": item.property_id,
                "tool": item.tool,
                "message": item.message,
                "fix": item.fix,
                "related": [
                    {"path": other.path, "line": other.line, "rule_id": other.rule_id}
                    for other in item.related
                ],
            }
            for item in diagnostics
        ],
        "skipped": [
            {
                "check": item.check,
                "path": item.path,
                "subject": item.subject,
                "reason": item.reason,
                "incomplete": item.incomplete,
            }
            for item in skipped
        ],
        "configuration_errors": list(report.config_errors),
        "deep": None
        if deep is None
        else {
            "depth": deep.depth,
            "timeout_seconds": deep.timeout_s,
            "questions": deep.questions,
            "assumptions": list(deep.assumptions),
        },
        "summary": {
            "errors": report.count(Severity.ERROR),
            "warnings": report.count(Severity.WARNING),
            "info": report.count(Severity.INFO),
            "exit_code": exit_code,
        },
    }


def _print_human(report: Report, diagnostics: list[Diagnostic], skipped: list[Skipped]) -> None:
    for item in diagnostics:
        where = item.path if item.line is None else f"{item.path}:{item.line}"
        subject = ""
        if item.rule_id is not None:
            subject = f"rule {item.rule_id!r}: "
        elif item.property_id is not None:
            subject = f"property {item.property_id!r}: "
        line = f"{where}: {item.severity.value} {item.code} {subject}{item.message}"
        print(clean_text(line))
        if item.fix:
            print(f"  fix: {clean_text(item.fix)}")
    for entry in skipped:
        place = f" {entry.path}" if entry.path else ""
        subject = f" {entry.subject}" if entry.subject else ""
        label = "not decided" if entry.incomplete else "skipped"
        print(clean_text(f"{label}: {entry.check}{place}{subject} ({entry.reason})"))
    if report.deep is not None:
        print(
            f"deep: {report.deep.questions} solver questions, bounded to depth "
            f"{report.deep.depth} under the tools.yaml model, {report.deep.timeout_s:g} s each"
        )
        for note in report.deep.assumptions:
            print(note)
    errors = report.count(Severity.ERROR)
    warnings = report.count(Severity.WARNING)
    info = report.count(Severity.INFO)
    print(f"{_plural(errors, 'error')}, {_plural(warnings, 'warning')}, {info} info")


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"
