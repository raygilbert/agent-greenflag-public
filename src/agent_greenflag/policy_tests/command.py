"""`greenflag test [PATH] [--rules PATH] [--format text|json]`: run policy test suites.

PATH is one suite file, or a folder searched recursively for .yaml and .yml files (default:
policy-tests/, so application tests elsewhere are never collected). Files run in path order and
scenarios in the order written. Every file is validated against the rules before any scenario
runs, so a bad file stops the run with nothing half done.

Exit codes: 0 every scenario passed (and there was at least one), 1 an expectation or a setup
step failed, 2 invalid input, nothing collected, rules that cannot load, or an engine error.
Independent scenarios keep running after a failure or an engine error.

JSON output is one document (schema_version 1) with a result per scenario and the totals. It
holds no timings and no call arguments, so two runs over the same files print the same bytes.
Nothing is written to the workspace.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from agent_greenflag.engine.builtin import BuiltinEngine, clean_text
from agent_greenflag.policy_tests.runner import (
    CaseResult,
    Outcome,
    check_against_rules,
    run_suite,
)
from agent_greenflag.policy_tests.suite import Suite, SuiteError, load_suite
from agent_greenflag.workspace import DEFAULT_RULES, RuleLoadError, load_rule_set

DEFAULT_TESTS = Path("policy-tests")
SUITE_SUFFIXES = (".yaml", ".yml")
OUTPUT_SCHEMA_VERSION = 1
FORMATS = ("text", "json")
PROG = "greenflag test"


class _ArgumentParser(argparse.ArgumentParser):
    """Reports a usage error as one line, not argparse's multi-line usage block."""

    def error(self, message: str) -> NoReturn:
        print(f"{PROG}: {message}", file=sys.stderr)
        raise SystemExit(2)


class _CollectError(Exception):
    """PATH cannot be read as suites."""


def run_test(args: Sequence[str]) -> int:
    """Run the policy tests. Return the exit code (0 passed, 1 failed, 2 cannot run)."""
    parser = _ArgumentParser(prog=PROG)
    parser.add_argument("path", nargs="?", type=Path, default=DEFAULT_TESTS)
    parser.add_argument("--rules", type=Path, default=DEFAULT_RULES)
    parser.add_argument("--format", choices=FORMATS, default="text")
    try:
        options = parser.parse_args(list(args))
    except SystemExit:
        return 2
    as_json = options.format == "json"
    try:
        files = collect(options.path)
        rules = load_rule_set(options.rules)
    except (_CollectError, RuleLoadError) as err:
        return _invalid([str(err)], as_json)
    suites: list[Suite] = []
    errors: list[str] = []
    first_seen: dict[str, str] = {}
    for path in files:
        try:
            suite = load_suite(path, _shown(path))
            check_against_rules(suite, rules)
        except SuiteError as err:
            errors.append(str(err))
            continue
        for case in suite.cases:
            location = f"{suite.source}:{case.line}"
            if case.name in first_seen:
                errors.append(
                    f"{location}: duplicate scenario name {case.name!r} "
                    f"(first at {first_seen[case.name]})"
                )
            else:
                first_seen[case.name] = location
        suites.append(suite)
    if errors:
        return _invalid(errors, as_json)
    engine = BuiltinEngine(rules)
    results = [result for suite in suites for result in run_suite(engine, suite)]
    _print(results, as_json)
    return _exit_code(results)


def collect(path: Path) -> list[Path]:
    """The suite files at path: the file itself, or a folder's .yaml and .yml files in path order.

    A folder is walked without following symlinked folders. Raises _CollectError when path is
    missing or a folder holds no suite file.
    """
    if not path.exists() and not path.is_symlink():
        raise _CollectError(f"cannot read tests: {_shown(path)} does not exist")
    if not path.is_dir() or path.is_symlink():
        return [path]
    found: list[Path] = []
    for folder, subfolders, names in os.walk(path, followlinks=False):
        subfolders.sort()
        found.extend(Path(folder) / name for name in names if name.endswith(SUITE_SUFFIXES))
    if not found:
        raise _CollectError(f"no tests collected: no .yaml or .yml files in {_shown(path)}")
    return sorted(found, key=lambda file: file.relative_to(path).parts)


def _shown(path: Path) -> str:
    return clean_text(path.as_posix())


def _exit_code(results: Sequence[CaseResult]) -> int:
    if any(result.status == "error" for result in results):
        return 2
    if any(result.status == "fail" for result in results):
        return 1
    return 0


def _totals(results: Sequence[CaseResult]) -> dict[str, int]:
    return {
        "cases": len(results),
        "passed": sum(result.status == "pass" for result in results),
        "failed": sum(result.status == "fail" for result in results),
        "errors": sum(result.status == "error" for result in results),
    }


def _invalid(errors: Sequence[str], as_json: bool) -> int:
    if as_json:
        document = {
            "schema_version": OUTPUT_SCHEMA_VERSION,
            "outcome": "invalid",
            "errors": [clean_text(error) for error in errors],
            "results": [],
            "totals": _totals([]),
        }
        print(json.dumps(document, indent=2, ensure_ascii=True))
    else:
        for error in errors:
            print(f"{PROG}: {clean_text(error)}", file=sys.stderr)
    return 2


def _print(results: Sequence[CaseResult], as_json: bool) -> None:
    if as_json:
        outcome = {0: "pass", 1: "fail", 2: "error"}[_exit_code(results)]
        document = {
            "schema_version": OUTPUT_SCHEMA_VERSION,
            "outcome": outcome,
            "errors": [],
            "results": [_result_json(result) for result in results],
            "totals": _totals(results),
        }
        print(json.dumps(document, indent=2, ensure_ascii=True))
        return
    for result in results:
        label = {"pass": "PASS", "fail": "FAIL", "error": "ERROR"}[result.status]
        print(f"{label} {result.source}: {clean_text(result.name)}")
        if result.status == "pass":
            continue
        print(f"  {result.message}")
        shown = result.actual if result.setup is None else result.setup.outcome
        if shown is not None:
            print(f"  reason: {shown.reason}")
    totals = _totals(results)
    print(
        f"{totals['cases']} tests: {totals['passed']} passed, {totals['failed']} failed, "
        f"{totals['errors']} errors"
    )


def _outcome_json(outcome: Outcome | None) -> dict[str, object] | None:
    if outcome is None:
        return None
    return {
        "decision": outcome.decision,
        "rule_ids": list(outcome.rule_ids),
        "reason": outcome.reason,
    }


def _result_json(result: CaseResult) -> dict[str, object]:
    setup = result.setup
    return {
        "file": result.source,
        "name": clean_text(result.name),
        "line": result.line,
        "status": result.status,
        "expected": {"decision": result.expected.decision, "rule": result.expected.rule},
        "actual": _outcome_json(result.actual),
        "setup_step": None
        if setup is None
        else {
            "index": setup.index,
            "line": setup.line,
            "tool": clean_text(setup.tool),
            "verdict": _outcome_json(setup.outcome),
        },
        "message": result.message,
    }
