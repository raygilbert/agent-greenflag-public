"""`greenflag check`: prove each property against the rules, or print a confirmed counterexample.

`greenflag check [--rules PATH] [--properties FILE] [--tools FILE] [--depth N] [--timeout S]
[--out DIR]` loads the rules, the tool model and the properties, checks that every name they use
is declared, then asks the solver about each property in file order.

Output on stdout, one block per property, then two closing lines:
    TIMEOUT <id>: not proved, stopped at depth D of M after S s. Raise --timeout or lower --depth.
    ok   <id>: proved to depth N (tools.yaml model, X s)
    warn <tool>: no allowed <tool> call within depth N, so every property on it holds trivially
    warn <tool>: could not tell whether <tool> can run within depth N (<reason>)
    FAIL <id>: counterexample in K calls (depth N, tools.yaml model), confirmed by the engine
      1. <tool> <args as JSON>   (followed by "at <UTC time>" when the rules use `within`)
      trace: <out>/<id>.jsonl
      replay it: greenflag replay <out>/ --rules <rules>/
    note: a proof assumes every call's arguments are present and match their tools.yaml types; ...
    note: time windows assume every event is stamped, in order, by one clock; ...
    proved under the tools.yaml model; unmodeled tools are invisible.
The notes and the limits line print whenever at least one property ran; the time-window note only
when a rule or property uses `within`. Errors go to stderr.

Reachability: after the properties, each distinct tool a property protects is searched for one
allowed call under the same rules, model and depth. A safety property also holds when the rules
forbid its tool outright, so a `warn` line says when that happened, or when the search could not
tell (timeout, or an expression the solver refuses: never reported as unreachable). A tool that
is reachable prints nothing. A warn line does not change the exit code.

A counterexample is saved only after `witness.confirm` replays it through the built-in engine, so
a prover bug is never reported as a finding. A property that proves removes its stale trace.

Exit codes: 0 every property proved, 1 at least one verified counterexample and nothing worse,
2 anything else: an input that does not load, an undecided property (timeout or an encoding the
solver refuses), an unconfirmed counterexample, a trace that cannot be written, or an unexpected
failure. Exit 2 wins over exit 1. Every property is attempted, so the report is complete.
"""

from __future__ import annotations

import argparse
import math
import shlex
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from agent_greenflag.engine.builtin import args_json, clean_text, display_value
from agent_greenflag.model import Event
from agent_greenflag.prove import witness
from agent_greenflag.prove.properties import PropertiesError, Property, load_properties
from agent_greenflag.prove.solver import (
    PLACEHOLDER_TS,
    Found,
    NotFound,
    Unknown,
    find_violation,
)
from agent_greenflag.prove.tool_model import (
    ReferenceCheckError,
    ToolModel,
    ToolModelError,
    check_references,
    load_tools,
)
from agent_greenflag.rules import CallTest, Condition, Rule
from agent_greenflag.workspace import (
    DEFAULT_RULES,
    RuleLoadError,
    SymlinkError,
    load_rule_files,
)

_T = TypeVar("_T")

PROVED_EXIT = 0
FAILED_EXIT = 1
ERROR_EXIT = 2

DEFAULT_PROPERTIES = Path("properties.yaml")
DEFAULT_TOOLS = Path("tools.yaml")
DEFAULT_OUT = Path("counterexamples")
DEFAULT_DEPTH = 8
MIN_DEPTH = 1
MAX_DEPTH = 32
DEFAULT_TIMEOUT_SECONDS = 60.0
PROGRESS_AFTER_SECONDS = 1.0

ASSUMPTION_NOTE = (
    "note: a proof assumes every call's arguments are present and match their tools.yaml types; "
    "the live gate does not enforce that by default."
)
WINDOW_NOTE = (
    "note: time windows assume every event is stamped, in order, by one clock; "
    "the live gate denies a windowed call when a time is missing, unreadable or in the future."
)
LIMITS_LINE = "proved under the tools.yaml model; unmodeled tools are invisible."


class CheckError(Exception):
    """The check cannot run. The message is the reason, printed on stderr."""


class CounterexampleFolderError(Exception):
    """The counterexample folder cannot be updated (a symlink, a permission, a bad name)."""


@dataclass(frozen=True, slots=True)
class Inputs:
    rules: tuple[Rule, ...]
    tools: ToolModel
    properties: tuple[Property, ...]


def run_check(argv: Sequence[str]) -> int:
    """Run `greenflag check` with the arguments after `check`. Returns the process exit code."""
    parser = _parser()
    parsed = parser.parse_args(list(argv))
    try:
        _require_plain_path("--out", parsed.out)
        _require_plain_path("--rules", parsed.rules)
        depth = _parse_depth(parsed.depth)
        timeout_s = _parse_timeout(parsed.timeout)
        inputs = load_inputs(Path(parsed.rules), Path(parsed.properties), Path(parsed.tools))
        if parsed.identity:
            from agent_greenflag.prove.strict import identity

            print(identity(inputs.rules, inputs.tools))
        return _check_all(inputs, depth, timeout_s, parsed.out, parsed.rules)
    except CheckError as err:
        _fail(str(err))
    except Exception as err:  # safety net: an unexpected failure must never read as proved or FAIL
        _fail(f"unexpected error {type(err).__name__}")
    return ERROR_EXIT


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="greenflag check",
        allow_abbrev=False,
        description="Prove each property against the current rules, or print a counterexample.",
    )
    parser.add_argument(
        "--rules", default=str(DEFAULT_RULES), help="a .dw rule file, or a folder of them"
    )
    parser.add_argument("--identity", action="store_true")
    parser.add_argument("--properties", default=str(DEFAULT_PROPERTIES), help="the properties file")
    parser.add_argument("--tools", default=str(DEFAULT_TOOLS), help="the tool model file")
    parser.add_argument(
        "--depth", default=str(DEFAULT_DEPTH), help=f"calls to search, {MIN_DEPTH} to {MAX_DEPTH}"
    )
    parser.add_argument(
        "--timeout",
        default=str(DEFAULT_TIMEOUT_SECONDS),
        help="seconds per property, shared across the deepening",
    )
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="folder for counterexample traces")
    return parser


def _fail(message: str) -> None:
    print(f"greenflag check: {clean_text(message)}", file=sys.stderr)


def _parse_depth(text: str) -> int:
    try:
        depth = int(text)
    except ValueError:
        depth = MIN_DEPTH - 1
    if not MIN_DEPTH <= depth <= MAX_DEPTH:
        raise CheckError(f"depth must be {MIN_DEPTH} to {MAX_DEPTH}, got {display_value(text)}")
    return depth


def _parse_timeout(text: str) -> float:
    try:
        seconds = float(text)
    except ValueError:
        seconds = math.nan
    if not math.isfinite(seconds) or seconds <= 0:
        raise CheckError(f"timeout must be a positive number of seconds, got {display_value(text)}")
    return seconds


def _require_plain_path(option: str, value: str) -> None:
    """Refuse a path the report would have to alter: it is echoed in the `replay it:` line."""
    if clean_text(value) != value:
        raise CheckError(f"{option} must not contain control, bidi or repeated space characters")


def _require_present(option: str, path: Path, rules_path: Path) -> None:
    """Point a user in an empty folder at `init` instead of a raw OS or loader message."""
    if not path.exists() and not path.is_symlink():
        if option != "--rules" and rules_path.exists():
            raise CheckError(
                f"{path} not found. Pass {option} PATH, or run 'greenflag init refunds' "
                "in a new folder and copy it from there."
            )
        raise CheckError(
            f"{path} not found. Run 'greenflag init refunds', 'coding' or 'oncall' here, "
            f"or pass {option} PATH."
        )


def load_inputs(rules_path: Path, properties_path: Path, tools_path: Path) -> Inputs:
    _require_present("--rules", rules_path, rules_path)
    _require_present("--properties", properties_path, rules_path)
    _require_present("--tools", tools_path, rules_path)
    try:
        by_file = load_rule_files(rules_path)
    except RuleLoadError as err:
        raise CheckError(str(err)) from err
    try:
        tools = load_tools(tools_path)
        properties = load_properties(properties_path)
    except (ToolModelError, PropertiesError) as err:
        raise CheckError(str(err)) from err
    if not properties:
        raise CheckError(f"{properties_path}: no properties defined")
    try:
        for path, rules in by_file:
            check_references(tools, rules, (), path, properties_path)
        check_references(tools, (), properties, rules_path, properties_path)
    except ReferenceCheckError as err:
        raise CheckError(str(err)) from err
    return Inputs(tuple(rule for _, rules in by_file for rule in rules), tools, properties)


def _check_all(inputs: Inputs, depth: int, timeout_s: float, out: str, rules: str) -> int:
    status = PROVED_EXIT
    for prop in inputs.properties:
        status = max(status, _check_one(inputs, prop, depth, timeout_s, Path(out), rules))
    for tool in dict.fromkeys(prop.tool for prop in inputs.properties):
        _warn_if_unreachable(inputs, tool, depth, timeout_s)
    print(ASSUMPTION_NOTE)
    conditions = [c for rule in inputs.rules for c in rule.conditions]
    conditions += [c for prop in inputs.properties for c in prop.conditions]
    if _uses_windows(conditions):
        print(WINDOW_NOTE)
    print(LIMITS_LINE)
    return status


def reachable(
    inputs: Inputs, tool: str, depth: int, timeout_s: float
) -> Found | NotFound | Unknown:
    """Search for one allowed call to tool. Found holds a run the engine confirmed allows it.

    A Found that the engine does not confirm becomes Unknown, so a prover bug never reads as
    reachable, and running out of time is Unknown, never NotFound.
    """
    target = Property(f"reach-{tool}", "reachability", tool, (), 0)
    outcome = find_violation(inputs.rules, inputs.tools, target, depth=depth, timeout_s=timeout_s)
    if isinstance(outcome, Found) and not witness.confirm(inputs.rules, target, outcome.events):
        return Unknown("the example the solver found was not confirmed by the engine")
    return outcome


def _warn_if_unreachable(inputs: Inputs, tool: str, depth: int, timeout_s: float) -> None:
    shown = display_value(tool)
    try:
        outcome = reachable(inputs, tool, depth, timeout_s)
    except Exception as err:  # a warning must never stop the report or change the exit code
        outcome = Unknown(f"unexpected error {type(err).__name__}")
    match outcome:
        case Found():
            return
        case NotFound():
            print(
                f"warn {shown}: no allowed {shown} call within depth {depth}, "
                "so every property on it holds trivially"
            )
        case Unknown():
            print(
                f"warn {shown}: could not tell whether {shown} can run within depth {depth} "
                f"({clean_text(outcome.reason)})"
            )


def _uses_windows(conditions: Sequence[Condition]) -> bool:
    return any(not isinstance(c, CallTest) and c.window is not None for c in conditions)


def _check_one(
    inputs: Inputs, prop: Property, depth: int, timeout_s: float, out: Path, rules: str
) -> int:
    """Decide one property and print its block. Never raises (other than interrupts)."""
    shown = display_value(prop.id)
    try:
        started = time.monotonic()
        reached = [0]

        def on_depth(step: int) -> None:
            reached[0] = step
            _progress(started, step, depth)

        outcome = find_violation(
            inputs.rules,
            inputs.tools,
            prop,
            depth=depth,
            timeout_s=timeout_s,
            on_depth=on_depth,
        )
        elapsed = time.monotonic() - started
        match outcome:
            case NotFound():
                _update_folder(lambda: witness.remove_stale(out, prop.id))
                print(
                    f"ok   {shown}: proved to depth {outcome.depth} (tools.yaml model, "
                    f"{elapsed:.1f} s)"
                )
                return PROVED_EXIT
            case Found():
                return _report_found(inputs, prop, outcome.events, depth, out, rules)
            case Unknown():
                if outcome.reason == "timeout":
                    print(
                        f"TIMEOUT {shown}: not proved, stopped at depth {reached[0]} of {depth} "
                        f"after {elapsed:.0f} s. Raise --timeout or lower --depth."
                    )
                else:
                    _fail(f"property {shown}: not proved, {outcome.reason}")
                return ERROR_EXIT
    except CounterexampleFolderError as err:
        _fail(f"property {shown}: cannot update counterexample folder: {err}")
    except Exception as err:  # safety net, includes RecursionError and MemoryError
        _fail(f"property {shown}: unexpected error {type(err).__name__}")
    return ERROR_EXIT


def _progress(started: float, step: int, depth: int) -> None:
    """Tell stderr which depth is starting, once the property has run past the threshold."""
    if time.monotonic() - started >= PROGRESS_AFTER_SECONDS:
        print(f"depth {step} of {depth}...", file=sys.stderr)


def _update_folder(action: Callable[[], _T]) -> _T:
    """Run a counterexample-folder write; only its own failures become CounterexampleFolderError."""
    try:
        return action()
    except (SymlinkError, OSError, ValueError) as err:
        raise CounterexampleFolderError(str(err)) from err


def _report_found(
    inputs: Inputs,
    prop: Property,
    events: Sequence[Event],
    depth: int,
    out: Path,
    rules: str,
) -> int:
    shown = display_value(prop.id)
    if not witness.confirm(inputs.rules, prop, events):
        _fail(f"prover bug: counterexample not confirmed by the engine (property {shown})")
        return ERROR_EXIT
    path = _update_folder(lambda: witness.write_counterexample(out, prop.id, events))
    calls = f"{len(events)} call" if len(events) == 1 else f"{len(events)} calls"
    print(
        f"FAIL {shown}: counterexample in {calls} (depth {depth}, tools.yaml model), "
        "confirmed by the engine"
    )
    for number, event in enumerate(events, start=1):
        when = "" if event.ts == PLACEHOLDER_TS else f" at {display_value(event.ts)}"
        print(f"  {number}. {display_value(event.call.tool)} {args_json(event.call.args)}{when}")
    print(f"  trace: {clean_text(str(path))}")
    print(f"  replay it: {_replay_command(out, rules)}")
    return FAILED_EXIT


def _replay_command(out: Path, rules: str) -> str:
    out_text = str(out).rstrip("/") + "/"
    rules_text = rules.rstrip("/") + "/" if Path(rules).is_dir() else rules
    return f"greenflag replay {shlex.quote(out_text)} --rules {shlex.quote(rules_text)}"
