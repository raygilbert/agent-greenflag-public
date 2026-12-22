"""`greenflag init <example>`: write one example's starter files into a folder, or write nothing.

The example data comes in as Starter values (the cli wires the real examples). This module knows
the file layout, the refusals, and the rollback, not the example content.

All-or-nothing: every target is checked before the first write. Each file is created with an
exclusive create, so an existing file is never truncated. If a later write fails, or the run is
interrupted (KeyboardInterrupt), every file and folder this run created is removed and the
interrupt propagates. Only OSError is wrapped into InitError. The rollback is best effort: a
removal that fails is skipped, and the error reported is the original write error.
"""

from __future__ import annotations

import contextlib
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from agent_greenflag.model import Event
from agent_greenflag.traces import write_events
from agent_greenflag.workspace import (
    DEFAULT_RULES,
    DEFAULT_TRACES,
    INTERVENTIONS_FILE,
    RULE_FILE_SUFFIX,
)

PROPERTIES_FILE = Path("properties.yaml")
TOOLS_FILE = Path("tools.yaml")
POLICY_TESTS_DIR = Path("policy-tests")
TRACE_SUFFIX = ".jsonl"


MAX_SEED_DIGITS = 9  # int() refuses very long digit strings; no data set needs more


@dataclass(frozen=True)
class Starter:
    """Starter files for one example: rules, two data files, trace sessions, optional extras."""

    rules: str
    properties: str
    tools: str
    sessions: Callable[[], list[list[Event]]]
    # Rows for interventions.jsonl at the folder root. None: the example has no labels.
    interventions: Callable[[], list[dict[str, object]]] | None = None
    # Text of policy-tests/<example>.yaml for `greenflag test`. None: the example has none.
    policy_tests: str | None = None
    # Rebuild this starter for another seed. None: the example has one fixed data set.
    with_seed: Callable[[int], Starter] | None = None


class InitError(Exception):
    """The folder cannot take the starter files. The message names the path, relative to root."""


@dataclass
class _Writes:
    """What this run created, in creation order, so a failed run can undo it."""

    dirs: list[Path] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)

    def rollback(self) -> None:
        for path in reversed(self.files):
            with contextlib.suppress(OSError):
                path.unlink()
        for folder in reversed(self.dirs):
            with contextlib.suppress(OSError):
                folder.rmdir()


def run_init(args: Sequence[str], starters: Mapping[str, Starter], root: Path) -> int:
    """Write the starter files for args[0] under root. Return the exit code (0 ok, 2 refused)."""
    usage = f"usage: greenflag init <{'|'.join(starters)}> [--seed N]"
    seed: int | None = None
    if len(args) == 3 and args[1] == "--seed":
        if not (args[2].isascii() and args[2].isdigit() and len(args[2]) <= MAX_SEED_DIGITS):
            print(f"greenflag init: seed must be 1 to {MAX_SEED_DIGITS} digits", file=sys.stderr)
            return 2
        seed = int(args[2])
    elif len(args) != 1:
        print(usage, file=sys.stderr)
        return 2
    name = args[0]
    starter = starters.get(name)
    if starter is None:
        choices = ", ".join(starters)
        print(
            f"greenflag init: unknown example {name!r}. Choose one of: {choices}", file=sys.stderr
        )
        return 2
    if seed is not None:
        if starter.with_seed is None:
            print(
                f"greenflag init: {name} has one data set, so --seed does not apply",
                file=sys.stderr,
            )
            return 2
        starter = starter.with_seed(seed)
    try:
        return _write_example(name, starter, root)
    except InitError as err:
        print(f"greenflag init: {err}", file=sys.stderr)
        return 2


def _write_example(name: str, starter: Starter, root: Path) -> int:
    rules_dir = DEFAULT_RULES
    traces_dir = DEFAULT_TRACES
    rules_file = rules_dir / f"{name}{RULE_FILE_SUFFIX}"
    sessions = starter.sessions()
    trace_files = [traces_dir / f"{events[0].session}{TRACE_SUFFIX}" for events in sessions]
    labels = None if starter.interventions is None else starter.interventions()
    label_files = [] if labels is None else [Path(INTERVENTIONS_FILE)]
    tests_file = None if starter.policy_tests is None else POLICY_TESTS_DIR / f"{name}.yaml"
    test_files = [] if tests_file is None else [tests_file]
    folders = (rules_dir, traces_dir, *([] if tests_file is None else [POLICY_TESTS_DIR]))
    new_files = [rules_file, PROPERTIES_FILE, TOOLS_FILE, *trace_files, *label_files, *test_files]
    _preflight(root, folders, new_files)

    writes = _Writes()
    try:
        for folder in folders:
            _make_folder(root / folder, writes)
        _create_text(root / rules_file, _with_newline(starter.rules), writes)
        _create_text(root / PROPERTIES_FILE, starter.properties, writes)
        _create_text(root / TOOLS_FILE, starter.tools, writes)
        for path, events in zip(trace_files, sessions, strict=True):
            _claim(root / path, writes)
            write_events(root / path, events)
        if labels is not None:
            _create_text(root / INTERVENTIONS_FILE, _jsonl(labels), writes)
        if tests_file is not None and starter.policy_tests is not None:
            _create_text(root / tests_file, starter.policy_tests, writes)
    except OSError as err:
        writes.rollback()
        raise InitError(f"cannot write the starter files: {err}") from err
    except BaseException:
        writes.rollback()
        raise
    return _report(name, len(sessions), labelled=labels is not None, tests=tests_file)


def _preflight(root: Path, folders: Sequence[Path], files: Sequence[Path]) -> None:
    for folder in folders:
        target = root / folder
        if target.is_symlink():
            raise InitError(f"refusing symlink {folder}")
        if target.exists() and not target.is_dir():
            raise InitError(f"{folder} exists and is not a folder")
    for relative in files:
        target = root / relative
        if target.is_symlink():
            raise InitError(f"refusing symlink {relative}")
        if target.exists():
            raise InitError(f"refusing to overwrite existing {relative}")


def _make_folder(folder: Path, writes: _Writes) -> None:
    if folder.exists():
        return
    folder.mkdir()
    writes.dirs.append(folder)


def _claim(path: Path, writes: _Writes) -> None:
    """Create an empty file, failing if it exists, and record it before anything is written."""
    path.touch(exist_ok=False)
    writes.files.append(path)


def _create_text(path: Path, text: str, writes: _Writes) -> None:
    _claim(path, writes)
    path.write_text(text, encoding="utf-8")


def _jsonl(rows: Sequence[Mapping[str, object]]) -> str:
    return "".join(json.dumps(row) + "\n" for row in rows)


def _with_newline(text: str) -> str:
    return text if text.endswith("\n") else text + "\n"


def _report(name: str, session_count: int, *, labelled: bool, tests: Path | None) -> int:
    print(
        f"initialized {name}: rules/{name}{RULE_FILE_SUFFIX}, {PROPERTIES_FILE}, {TOOLS_FILE}, "
        f"traces/ ({session_count} sessions)"
        + (f", {INTERVENTIONS_FILE}" if labelled else "")
        + (f", {tests.as_posix()}" if tests is not None else "")
    )
    if labelled:
        print("Next:")
        print(f"  greenflag learn {DEFAULT_TRACES}/")
        return 0
    print(f"Next: greenflag check (prove {PROPERTIES_FILE}), or greenflag replay {DEFAULT_TRACES}/")
    return 0
