"""`greenflag discover`: the command line, the choice of source and the exit codes.

Exit codes: 0 written with no known loss, 1 written as an approximation with --allow-lossy, 2
nothing written (a known loss without --allow-lossy, a refused source, an unreadable or invalid
input, a transport error, or a destination that exists without --force). Diagnostics go to
stderr; the YAML goes to stdout unless --out names a file.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from agent_greenflag.prove.discover.diagnostics import DiscoverError, Severity, sort_key
from agent_greenflag.prove.discover.output import publish, render
from agent_greenflag.prove.discover.sources import Collector, from_json_schema, from_mcp_tools

PROG = "greenflag discover"
SEPARATOR = "--"
DEFAULT_TIMEOUT = 30.0


class _Parser(argparse.ArgumentParser):
    """Reports a usage error as one line, as the other commands do."""

    def error(self, message: str) -> NoReturn:
        raise DiscoverError(message)


def _parser() -> _Parser:
    parser = _Parser(prog=PROG, add_help=False, allow_abbrev=False)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--json-schema", type=Path)
    source.add_argument("--mcp-tools", type=Path)
    source.add_argument("--openapi", type=Path)
    source.add_argument("--mcp", action="store_true")
    source.add_argument("--demo", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--allow-lossy", action="store_true")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    return parser


def run_discover(args: Sequence[str]) -> int:
    """Run discover with the words after `discover`. Returns the exit code."""
    try:
        return _run(list(args))
    except DiscoverError as err:
        print(f"{PROG}: {err}", file=sys.stderr)
        return 2


def _run(args: list[str]) -> int:
    command: list[str] = []
    if SEPARATOR in args:
        split = args.index(SEPARATOR)
        args, command = args[:split], args[split + 1 :]
    options = _parser().parse_args(args)
    if options.mcp and not command:
        raise DiscoverError(
            "--mcp needs the server command after --, e.g. --mcp -- python server.py"
        )
    if command and not options.mcp:
        raise DiscoverError("a command after -- is only read with --mcp")
    if options.force and options.out is None:
        raise DiscoverError("--force only applies with --out")
    if not 0 < options.timeout <= 600:
        raise DiscoverError("--timeout must be more than 0 and at most 600 seconds")
    if (
        options.out is not None
        and not options.force
        and (options.out.exists() or options.out.is_symlink())
    ):
        raise DiscoverError(
            f"{options.out} exists; pass --force to replace it (manual edits are lost)"
        )
    collector, source = _collect(options, command)
    return _finish(collector, source, options.out, force=options.force, allow=options.allow_lossy)


def _collect(options: argparse.Namespace, command: list[str]) -> tuple[Collector, str]:
    if options.json_schema is not None:
        return from_json_schema(options.json_schema), f"JSON Schema {options.json_schema}"
    if options.mcp_tools is not None:
        return from_mcp_tools(options.mcp_tools), f"saved MCP tools/list {options.mcp_tools}"
    if options.openapi is not None:
        from agent_greenflag.prove.discover.openapi import from_openapi

        return from_openapi(options.openapi), f"OpenAPI {options.openapi}"
    from agent_greenflag.prove.discover.mcp_client import from_live_mcp

    if options.demo:
        # Use the installed CLI interpreter even when the shell has no Python on PATH.
        # Discovery never calls tools, so the sample server has nothing to log.
        import os

        demo = [
            sys.executable,
            "-I",
            "-m",
            "agent_greenflag.testing",
            "upstream",
            "--log",
            os.devnull,
        ]
        return from_live_mcp(demo, options.timeout), "the bundled MCP demo"
    name = Path(command[0]).name
    return from_live_mcp(command, options.timeout), f"a live MCP server ({name})"


def _finish(
    collector: Collector, source: str, out: Path | None, *, force: bool, allow: bool
) -> int:
    found = sorted(collector.found, key=sort_key)
    for diagnostic in found:
        print(diagnostic.line(), file=sys.stderr)
    fatal = sum(1 for d in found if d.severity is Severity.FATAL)
    lossy = len(found) - fatal
    if fatal:
        raise DiscoverError(f"refused: {fatal} problem(s) above. Nothing was written.")
    if not collector.tools:
        raise DiscoverError(f"no tools could be modeled from {source}. Nothing was written.")
    if lossy and not allow:
        raise DiscoverError(
            f"refused: {lossy} known loss(es) above. Nothing was written. "
            "--allow-lossy writes the approximation (exit 1)."
        )
    publish(render(collector.tools, source, lossy), collector.tools, out, force=force)
    count = len(collector.tools)
    if out is not None:
        print(f"wrote {out}: {count} tool(s)")
        print(f"Next: review it, then greenflag check --tools {out}")
    if lossy:
        print(
            f"{PROG}: warning: wrote an approximation with {lossy} known loss(es) listed above",
            file=sys.stderr,
        )
        return 1
    return 0
