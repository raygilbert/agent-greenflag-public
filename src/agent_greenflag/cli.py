"""Command-line entry point: parses the command word and hands the rest to its module."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NoReturn

from agent_greenflag.cli_help import (
    COMMAND_HELP,
    FAIL_CLOSED_HELP_COMMANDS,
    HELP_FLAGS,
    VERSION_FLAGS,
    asks_for_help,
    unknown_command_line,
    usage,
)
from agent_greenflag.diff import run_diff
from agent_greenflag.engine.validation import ValidatedEngine
from agent_greenflag.examples import coding, oncall, refunds
from agent_greenflag.examples.rules import CODING_RULES, ONCALL_RULES, REFUND_RULES
from agent_greenflag.gate.hook import run_hook
from agent_greenflag.gate.mcp_proxy import run_serve
from agent_greenflag.importers.claude_code import ImportError_, write_imported_trace
from agent_greenflag.init import Starter, run_init
from agent_greenflag.replay import ReplayError, run_replay
from agent_greenflag.workspace import DEFAULT_TRACES

ONCALL_SEED = 1
DISTRIBUTION = "agent-greenflag"


def _oncall_starter(seed: int) -> Starter:
    return Starter(
        rules=f"version 1\n{ONCALL_RULES}",
        properties=oncall.PROPERTIES,
        tools=oncall.TOOLS,
        sessions=lambda: oncall.sessions(seed),
        interventions=lambda: oncall.interventions(seed),
        with_seed=_oncall_starter,
    )


STARTERS: Mapping[str, Starter] = {
    "refunds": Starter(
        rules=REFUND_RULES,
        properties=refunds.PROPERTIES,
        tools=refunds.TOOLS,
        sessions=refunds.sessions,
        policy_tests=refunds.POLICY_TESTS,
    ),
    "coding": Starter(
        rules=CODING_RULES,
        properties=coding.PROPERTIES,
        tools=coding.TOOLS,
        sessions=coding.sessions,
    ),
    "oncall": _oncall_starter(ONCALL_SEED),
}


def _exit_with_help(text: str, exit_code: int) -> NoReturn:
    """Print help and exit. Exit 0 goes to stdout; any other code (hook) goes to stderr.

    Runs before any adapter reads stdin or loads rules.
    """
    stream = sys.stdout if exit_code == 0 else sys.stderr
    print(text.rstrip("\n"), file=stream)
    raise SystemExit(exit_code)


class _ImportArgumentParser(argparse.ArgumentParser):
    """Reports a usage error as one line, not argparse's multi-line usage block."""

    def error(self, message: str) -> NoReturn:
        print(f"greenflag import: {message}", file=sys.stderr)
        raise SystemExit(2)


def run_import(args: Sequence[str]) -> int:
    """Import a Claude Code transcript as a trace. Return the exit code (0 ok, 2 refused)."""
    parser = _ImportArgumentParser(prog="greenflag import")
    parser.add_argument("transcript", type=Path)
    parser.add_argument("--traces", type=Path, default=DEFAULT_TRACES)
    try:
        options = parser.parse_args(list(args))
    except SystemExit:
        # _ImportArgumentParser.error already printed the one-line message.
        return 2
    try:
        written = write_imported_trace(options.transcript, options.traces)
    except (ImportError_, OSError) as err:
        print(f"greenflag import: {err}", file=sys.stderr)
        return 2
    print(written)
    print(f"Next: greenflag replay {options.traces}/")
    return 0


def _incident_labels() -> frozenset[str]:
    """The incident labels in interventions.jsonl in the current folder, the file `learn` reads.

    A missing file means no labels; a bad one raises ReplayError, so replay fails closed.
    """
    # Lazy: keeps the learn package off cold start.
    from agent_greenflag.learn.interventions import InterventionsError, incident_sessions

    try:
        return incident_sessions(Path.cwd())
    except InterventionsError as err:
        raise ReplayError(str(err)) from err


# Options that only `diff --prove` takes. Any of them routes `diff` to the proof mode, so a missing
# --prove gets a clear message instead of the trace diff's "unrecognized arguments".
PROOF_OPTIONS = ("--prove", "--tools", "--depth", "--timeout", "--out", "--format")


def _wants_prove(args: Sequence[str]) -> bool:
    """Whether `diff` asks for the proof mode: any proof-only option, with or without `=value`.

    Kept here, not in prove.policydiff, so a plain trace diff never imports the prover.
    """
    return any(arg.split("=", 1)[0] in PROOF_OPTIONS for arg in args)


def installed_version() -> str:
    """The installed agent-greenflag version, or "unknown" when run from source without install."""
    # Lazy: importlib.metadata adds start-up time that every hook call would pay.
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version(DISTRIBUTION)
    except PackageNotFoundError:
        return "unknown"


def _strict_loader(rules: Path, tools: Path) -> ValidatedEngine:
    from agent_greenflag.prove.strict import load_strict

    return load_strict(rules, tools)


def main(argv: list[str] | None = None) -> int:
    """Run the agent-greenflag CLI and return the process exit code."""
    args = sys.argv[1:] if argv is None else argv
    command = args[0] if args else ""
    if command in HELP_FLAGS:
        _exit_with_help(usage(), 0)
    if command in VERSION_FLAGS:
        print(f"greenflag {installed_version()}")
        return 0
    if command in COMMAND_HELP and asks_for_help(command, args[1:]):
        fail_closed = command in FAIL_CLOSED_HELP_COMMANDS
        _exit_with_help(COMMAND_HELP[command], 2 if fail_closed else 0)
    if command == "hook":
        return run_hook(args[1:], loader=_strict_loader)
    if command == "serve":
        return run_serve(args[1:], loader=_strict_loader)
    if command == "replay":
        return run_replay(args[1:], _incident_labels)
    if command == "diff":
        if _wants_prove(args[1:]):
            # Lazy: the proof mode imports the prover (z3, yaml), which cold start must not load.
            from agent_greenflag.prove.policydiff import run_prove_diff

            return run_prove_diff(args[1:])
        return run_diff(args[1:])
    if command == "init":
        return run_init(args[1:], STARTERS, Path.cwd())
    if command == "import":
        return run_import(args[1:])
    if command == "check":
        # Lazy: importing the prover pulls in z3 and yaml, which cold start must not load.
        from agent_greenflag.prove.check import run_check

        return run_check(args[1:])
    if command == "lint":
        # Lazy: lint reads tools.yaml (yaml), which cold start must not load. It never loads z3
        # unless --deep is given.
        from agent_greenflag.prove.lint import run_lint

        return run_lint(args[1:])
    if command == "test":
        # Lazy: policy tests read YAML, which cold start must not load.
        from agent_greenflag.policy_tests.command import run_test

        return run_test(args[1:])
    if command == "learn":
        # Lazy: learn imports the prover (z3, yaml), which cold start must not load.
        from agent_greenflag.learn.command import run_learn

        return run_learn(args[1:])
    if command == "review":
        # Lazy: review re-verifies with the prover (z3, yaml), which cold start must not load.
        from agent_greenflag.learn.review import run_review

        return run_review(args[1:])
    if command == "discover":
        # Lazy: discover reads YAML and the tool model, which cold start must not load.
        from agent_greenflag.prove.discover.command import run_discover

        return run_discover(args[1:])
    if command == "mark":
        # Lazy: mark writes through the learn package, which cold start must not load.
        from agent_greenflag.learn.mark import run_mark

        return run_mark(args[1:])
    if command and not command.startswith("-"):
        print(unknown_command_line(command), file=sys.stderr)
    print(usage(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
