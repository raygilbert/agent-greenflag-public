"""Claude Code hook adapter for the gate.

`greenflag hook` runs as a PreToolUse command hook. It reads the event JSON on stdin, decides
the call against the session's trace, appends the decision, and exits 0 (allow) or 2 (deny, with
the reason on stderr). `greenflag hook --post` runs as a PostToolUse hook. It appends the tool
result as a result line for the matching allowed decision, so result-dependent rules can look back
at it from later calls.

Protocol, checked online on 2026-12-03 (https://code.claude.com/docs/en/hooks):
- Both events send session_id, tool_name, tool_input and tool_use_id on stdin. PostToolUse also
  sends tool_response. tool_use_id pairs pre and post events when supplied.
- PreToolUse exit 2 blocks the call and Claude Code shows stderr to the agent. Exit 0 allows.
- Exit 1 is a non-blocking error for PreToolUse, so the call would run. The hook never exits 1
  there. PostToolUse cannot block at all, so a failed record exits 1 and prints to stderr.

Fail closed: every error that stops a PreToolUse decision exits 2 with a short reason. Empty
rules, unknown or colliding tool_input keys, a stdin over MAX_STDIN_CHARS, a symlinked trace or
lock file, and a corrupt trace all count as errors.

The session lock, trace read and append, session id check, and rule loading live in
agent_greenflag.gate.session, shared with the MCP proxy. See that module for the concurrency model.

Tool mapping: agent_greenflag.tool_mapping turns a Claude Code tool call into the rule-facing call.
The importer uses the same mapping, so replayed transcripts see the calls the hook saw.

This module is an adapter. Only agent_greenflag.cli imports it.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from agent_greenflag.engine import RuleEngine
from agent_greenflag.engine.validation import StrictLoader
from agent_greenflag.gate.core import Gate, _utc_now
from agent_greenflag.gate.session import (
    SessionError,
    awaiting_result,
    check_session_id,
    ensure_folder,
    load_engine,
    read_history,
    record_result,
    session_lock,
    strict_engine,
    trace_path,
)
from agent_greenflag.model import Call, Verdict
from agent_greenflag.tool_mapping import CLAUDE_CODE_TOOLS, CallShapeError, call_for_tool
from agent_greenflag.workspace import DEFAULT_RULES, DEFAULT_TRACES

ALLOW_EXIT = 0
DENY_EXIT = 2
POST_FAILURE_EXIT = 1

MAX_STDIN_CHARS = 1 << 20


_CLAUDE_CODE_TOOLS = CLAUDE_CODE_TOOLS


class HookError(SessionError):
    """The hook cannot decide or record a call. The message is the reason, without a prefix."""


@dataclass(frozen=True, slots=True)
class _Options:
    post: bool
    rules: Path
    traces: Path
    strict: Path | None


def run_hook(argv: Sequence[str], *, loader: StrictLoader | None = None) -> int:
    """Run `greenflag hook` with the arguments after `hook`. Returns the process exit code."""
    options = _parse_options(argv)
    try:
        engine = strict_engine(options.rules, options.strict, loader) if options.strict else None
    except SessionError as err:
        print(str(err), file=sys.stderr)
        return POST_FAILURE_EXIT if options.post else DENY_EXIT
    if options.post:
        return _run_post(options.traces, engine)
    return _run_pre(options.rules, options.traces, engine)


def _parse_options(argv: Sequence[str]) -> _Options:
    parser = argparse.ArgumentParser(
        prog="greenflag hook",
        description="Decide a Claude Code tool call from its hook JSON on stdin.",
    )
    parser.add_argument(
        "--post",
        action="store_true",
        help="record a PostToolUse result instead of deciding a PreToolUse call",
    )
    parser.add_argument(
        "--rules",
        default=str(DEFAULT_RULES),
        help="a .dw rule file, or a folder of them (default: rules/)",
    )
    parser.add_argument(
        "--traces",
        default=str(DEFAULT_TRACES),
        help="folder of <session>.jsonl trace files (default: traces/)",
    )
    parser.add_argument("--strict", type=Path)
    parsed = parser.parse_args(list(argv))
    return _Options(
        strict=parsed.strict,
        post=bool(parsed.post),
        rules=Path(parsed.rules),
        traces=Path(parsed.traces),
    )


def _run_pre(rules: Path, traces: Path, engine: RuleEngine | None) -> int:
    try:
        verdict = _decide(_read_stdin(), rules, traces, engine)
    except SessionError as err:
        print(f"denied: {err}", file=sys.stderr)
        return DENY_EXIT
    except Exception as err:
        print(f"denied: hook error: {type(err).__name__}", file=sys.stderr)
        return DENY_EXIT
    if verdict.allowed:
        return ALLOW_EXIT
    print(verdict.reason, file=sys.stderr)
    return DENY_EXIT


def _run_post(traces: Path, engine: RuleEngine | None) -> int:
    try:
        _record_result(_read_stdin(), traces, engine)
    except SessionError as err:
        print(f"greenflag hook --post: {err}", file=sys.stderr)
        return POST_FAILURE_EXIT
    except Exception as err:
        print(f"greenflag hook --post: result not recorded: {type(err).__name__}", file=sys.stderr)
        return POST_FAILURE_EXIT
    return ALLOW_EXIT


def _read_stdin() -> str:
    text = sys.stdin.read(MAX_STDIN_CHARS + 1)
    if len(text) > MAX_STDIN_CHARS:
        raise HookError(f"hook input exceeds {MAX_STDIN_CHARS} characters")
    return text


def _invocation(record: Mapping[str, object]) -> str | None:
    if "tool_use_id" not in record:
        return None
    value = record["tool_use_id"]
    if not isinstance(value, str) or not value:
        raise HookError("invalid tool_use_id")
    return "hook:" + value


def _decide(text: str, rules: Path, traces: Path, engine: RuleEngine | None = None) -> Verdict:
    record = _load_object(text)
    session = _session_id(record)
    call = _call_of(record)
    engine = engine or load_engine(rules)
    ensure_folder(traces)
    path = trace_path(traces, session)
    with session_lock(traces, session):
        history = read_history(path)
        handle = _invocation(record)
        if handle is not None and any(event.invocation_id == handle for event in history):
            raise HookError("duplicate tool_use_id")
        gate = Gate(engine, trace_path=path, session=session, invocation_id=handle)
        return gate.decide(history, call, seq=len(history))


def _record_result(text: str, traces: Path, engine: RuleEngine | None = None) -> None:
    record = _load_object(text)
    session = _session_id(record)
    call = _call_of(record)
    if "tool_response" not in record and record.get("hook_event_name") != "PostToolUseFailure":
        raise HookError("malformed hook input: tool_response is missing")
    path = trace_path(traces, session)
    with session_lock(traces, session):
        history = read_history(path)
        index = awaiting_result(history, call, _invocation(record))
        failed = record.get("hook_event_name") == "PostToolUseFailure"
        record_result(
            path,
            history[index],
            record.get("tool_response"),
            _utc_now(),
            engine=engine,
            outcome="failed" if failed else "succeeded",
        )


def _load_object(text: str) -> dict[str, object]:
    try:
        parsed: object = json.loads(text)
    except json.JSONDecodeError as err:
        raise HookError(f"malformed hook input: not JSON ({err.msg})") from err
    if not isinstance(parsed, dict):
        raise HookError("malformed hook input: expected a JSON object")
    return parsed


def _session_id(record: Mapping[str, object]) -> str:
    try:
        return check_session_id(record.get("session_id"))
    except SessionError as err:
        raise HookError(f"malformed hook input: {err}") from err


def _call_of(record: Mapping[str, object]) -> Call:
    tool_name = record.get("tool_name")
    if not isinstance(tool_name, str) or not tool_name:
        raise HookError("malformed hook input: tool_name must be a non-empty string")
    tool_input = record.get("tool_input")
    if not isinstance(tool_input, dict):
        raise HookError("malformed hook input: tool_input must be a JSON object")
    try:
        return call_for_tool(tool_name, tool_input, _CLAUDE_CODE_TOOLS)
    except CallShapeError as err:
        raise HookError(str(err)) from err
