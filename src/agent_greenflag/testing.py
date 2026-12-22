"""Test support for the MCP proxy: a deterministic fake upstream MCP server and a client driver.

The fake server speaks stdio MCP with four tools: echo(text), refund(order, amount),
terms_response(order, accepted) and crash (exits with CRASH_EXIT_CODE without answering). Each
tools/call it receives is appended to a log file, so a test can check what the upstream saw.

FakeMcpHarness starts `greenflag serve` in front of the fake server, as an MCP client would, and
drives it over stdio. This module imports nothing from the gate, so it stays outside the gate's
import rules. `python -m agent_greenflag.testing upstream --log PATH` runs the fake server.

Test support only. Production code does not import this module.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO

PROTOCOL_VERSION = "2025-06-18"
CRASH_EXIT_CODE = 3
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
STRAY_RESPONSE_ID = 999
_STOP_TIMEOUT_SECONDS = 10
_IGNORED_EOF_SLEEP_SECONDS = 60

_TOOLS: tuple[dict[str, object], ...] = (
    {
        "name": "echo",
        "description": "Return the text unchanged.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    {
        "name": "refund",
        "description": "Refund an amount on an order.",
        "inputSchema": {
            "type": "object",
            "properties": {"order": {"type": "integer"}, "amount": {"type": "number"}},
            "required": ["order", "amount"],
        },
    },
    {
        "name": "terms_response",
        "description": "Record whether the customer accepted the terms for an order.",
        "inputSchema": {
            "type": "object",
            "properties": {"order": {"type": "integer"}, "accepted": {"type": "boolean"}},
            "required": ["order", "accepted"],
        },
    },
    {
        "name": "crash",
        "description": "Exit without answering. For tests.",
        "inputSchema": {"type": "object", "properties": {}},
    },
)


LIST_MODES = ("normal", "malformed", "repeat-cursor", "silent", "error")


@dataclass(frozen=True, slots=True)
class Listing:
    """How tools/list answers. page_size 0 sends every tool on one page; mode misbehaves on the
    second page (or the only one): malformed sends a line that is not JSON, repeat-cursor sends
    the cursor it was given, silent never answers, error answers with a JSON-RPC error."""

    page_size: int = 0
    mode: str = "normal"


def run_upstream(
    log: Path,
    *,
    ignore_eof: bool = False,
    pid_file: Path | None = None,
    listing: Listing = Listing(),
) -> int:
    """Answer MCP requests on stdin, one JSON message per line, until stdin ends.

    ignore_eof keeps the process alive after stdin ends, as a misbehaving server might. pid_file
    gets this process id, so a test can check the process is gone. listing shapes tools/list.
    """
    if pid_file is not None:
        pid_file.write_text(str(os.getpid()), encoding="utf-8")
    for raw in sys.stdin.buffer:
        message: Mapping[str, object] = json.loads(raw)
        if _is_stray_call(message):
            _write(_result(STRAY_RESPONSE_ID, {}))  # an answer nobody asked for
        is_listing = message.get("method") == "tools/list" and "id" in message
        if is_listing and not _list_tools(message, listing):
            continue
        reply = _answer(message, log)
        if reply is not None:
            _write(reply)
    if ignore_eof:
        while True:
            time.sleep(_IGNORED_EOF_SLEEP_SECONDS)
    return 0


def _list_tools(message: Mapping[str, object], listing: Listing) -> bool:
    """Answer a tools/list as listing says. False when it was answered (or ignored) here."""
    if listing.page_size == 0 and listing.mode == "normal":
        return True
    params = message.get("params")
    cursor = params.get("cursor") if isinstance(params, dict) else None
    page = int(cursor.removeprefix("page-")) if isinstance(cursor, str) else 0
    misbehave = listing.mode != "normal" and (page == 1 or listing.page_size == 0)
    request_id = _integer_if_whole(message["id"])
    if misbehave and listing.mode == "malformed":
        sys.stdout.write("this is not json\n")
        sys.stdout.flush()
        return False
    if misbehave and listing.mode == "silent":
        return False
    if misbehave and listing.mode == "error":
        _write(_error(request_id, METHOD_NOT_FOUND, "tools/list is broken"))
        return False
    size = listing.page_size or len(_TOOLS)
    tools = list(_TOOLS[page * size : (page + 1) * size])
    result: dict[str, object] = {"tools": tools}
    if misbehave and listing.mode == "repeat-cursor":
        result["nextCursor"] = cursor if isinstance(cursor, str) else "page-0"
    elif (page + 1) * size < len(_TOOLS):
        result["nextCursor"] = f"page-{page + 1}"
    _write(_result(request_id, result))
    return False


def _write(message: Mapping[str, object]) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def _is_stray_call(message: Mapping[str, object]) -> bool:
    params = message.get("params")
    return (
        message.get("method") == "tools/call"
        and isinstance(params, dict)
        and (params.get("name") == "stray")
    )


def _answer(message: Mapping[str, object], log: Path) -> dict[str, object] | None:
    if "id" not in message or "method" not in message:
        return None  # notifications and client answers get no reply
    request_id = _integer_if_whole(message["id"])
    method = message["method"]
    if method == "initialize":
        return _result(
            request_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake-upstream", "version": "0.0.0"},
            },
        )
    if method == "tools/list":
        return _result(request_id, {"tools": list(_TOOLS)})
    if method == "tools/call":
        return _call_tool(request_id, message.get("params"), log)
    return _error(request_id, METHOD_NOT_FOUND, f"method not found: {method}")


def _integer_if_whole(value: object) -> object:
    # A typical server answers the id 1.0 with the integer 1, so the proxy must match them.
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _call_tool(request_id: object, params: object, log: Path) -> dict[str, object] | None:
    if not isinstance(params, dict):
        return _error(request_id, INVALID_PARAMS, "params must be an object")
    name = params.get("name")
    arguments = params.get("arguments", {})
    if not isinstance(name, str) or not isinstance(arguments, dict):
        return _error(request_id, INVALID_PARAMS, "name and arguments are required")
    _log_call(log, name, arguments)
    if name == "hold":
        return None  # never answers, so the request stays in flight
    if name == "crash":
        os._exit(CRASH_EXIT_CODE)
    answer = _tool_answer(name, arguments)
    if name == "stray":
        answer = ("stray answered", None)
    if answer is None:
        return _error(request_id, INVALID_PARAMS, f"unknown tool or bad arguments: {name}")
    text, structured = answer
    result: dict[str, object] = {"content": [{"type": "text", "text": text}], "isError": False}
    if structured is not None:
        result["structuredContent"] = structured
    return _result(request_id, result)


def _tool_answer(
    name: str, arguments: Mapping[str, object]
) -> tuple[str, dict[str, object] | None] | None:
    if name == "echo" and isinstance(arguments.get("text"), str):
        return str(arguments["text"]), None
    order = arguments.get("order")
    amount = arguments.get("amount")
    if name == "refund" and isinstance(order, int) and isinstance(amount, int | float):
        return f"refunded {amount} on order {order}", {"order": order, "amount": amount}
    accepted = arguments.get("accepted")
    if name == "terms_response" and isinstance(order, int) and isinstance(accepted, bool):
        return f"terms recorded for order {order}", {"order": order, "accepted": accepted}
    return None


def _log_call(log: Path, name: str, arguments: Mapping[str, object]) -> None:
    with log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"tool": name, "arguments": arguments}) + "\n")


def _result(request_id: object, result: dict[str, object]) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: object, code: int, text: str) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": text}}


@dataclass(frozen=True, slots=True)
class CallResult:
    """What the client saw for one tools/call: the text and whether it was an error."""

    text: str
    is_error: bool


class HarnessError(RuntimeError):
    """The harness could not talk to the proxy, e.g. the proxy closed its output."""


class FakeMcpHarness:
    """Runs `greenflag serve` in front of the fake upstream, and acts as the MCP client.

    Use as a context manager. The proxy reads rules from <root>/rules/<example>.dw and writes
    traces under <root>/traces, session id "harness". The fake upstream logs to <root>/upstream.log.
    """

    def __init__(
        self, root: Path, *, example: str, upstream_args: Sequence[str] = (), strict: bool = False
    ) -> None:
        self._root = root
        self._strict = strict
        self._example = example
        self._upstream_args = tuple(upstream_args)
        self._proc: subprocess.Popen[bytes] | None = None
        self._stderr: IO[bytes] | None = None
        self._last_id = 0

    @property
    def upstream_log(self) -> Path:
        return self._root / "upstream.log"

    @property
    def proxy_stderr(self) -> Path:
        return self._root / "proxy.stderr"

    def __enter__(self) -> FakeMcpHarness:
        rules = self._root / "rules" / f"{self._example}.dw"
        argv = [
            sys.executable,
            "-m",
            "agent_greenflag.cli",
            "serve",
            *(["--strict", str(self._root / "tools.yaml")] if self._strict else []),
            "--rules",
            str(rules),
            "--traces",
            str(self._root / "traces"),
            "--session",
            "harness",
            "--",
            sys.executable,
            "-m",
            "agent_greenflag.testing",
            "upstream",
            "--log",
            str(self.upstream_log),
            *self._upstream_args,
        ]
        self._stderr = self.proxy_stderr.open("wb")
        self._proc = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._stderr, cwd=self._root
        )
        self._initialize()
        return self

    def __exit__(self, *exc_info: object) -> None:
        proc = self._proc
        if proc is not None:
            self.close_client()
            try:
                proc.wait(timeout=_STOP_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if self._stderr is not None:
            self._stderr.close()

    def close_client(self) -> None:
        """End the client's input, as an MCP client does when it disconnects."""
        proc = self._proc
        if proc is None or proc.stdin is None:
            return
        with contextlib.suppress(OSError):
            proc.stdin.close()

    def call(self, name: str, arguments: Mapping[str, object]) -> CallResult:
        """Send tools/call and return the client's view of the answer."""
        request_id = self._next_id()
        params: dict[str, object] = {"name": name, "arguments": dict(arguments)}
        self.send({"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": params})
        return _call_result(self.receive())

    def send(self, message: Mapping[str, object]) -> None:
        self.send_raw(json.dumps(message).encode("utf-8"))

    def send_raw(self, body: bytes) -> None:
        stdin, _ = self._pipes()
        stdin.write(body + b"\n")
        stdin.flush()

    def receive(self) -> dict[str, object]:
        """Read the proxy's next message. Raises HarnessError if the proxy closed its output."""
        parsed: object = json.loads(self.receive_raw())
        if not isinstance(parsed, dict):
            raise HarnessError("the proxy sent a message that is not a JSON object")
        return parsed

    def receive_raw(self) -> bytes:
        _, stdout = self._pipes()
        line = stdout.readline()
        if not line:
            raise HarnessError("the proxy closed its output")
        return line

    def wait_for_exit(self) -> int:
        """Wait for the proxy process to end on its own and return its exit code."""
        proc = self._proc
        if proc is None:
            raise HarnessError("the proxy is not running")
        return proc.wait(timeout=_STOP_TIMEOUT_SECONDS)

    @property
    def server_calls(self) -> list[dict[str, object]]:
        """Every tools/call the fake upstream received, oldest first."""
        if not self.upstream_log.exists():
            return []
        calls: list[dict[str, object]] = []
        for line in self.upstream_log.read_text(encoding="utf-8").splitlines():
            parsed: object = json.loads(line)
            if isinstance(parsed, dict):
                calls.append(parsed)
        return calls

    def _initialize(self) -> None:
        self.send(
            {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "fake-client", "version": "0.0.0"},
                },
            }
        )
        self.receive()
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _next_id(self) -> int:
        self._last_id += 1
        return self._last_id

    def _pipes(self) -> tuple[IO[bytes], IO[bytes]]:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdout is None:
            raise HarnessError("the proxy is not running")
        return proc.stdin, proc.stdout


def _call_result(response: Mapping[str, object]) -> CallResult:
    error = response.get("error")
    if isinstance(error, dict):
        return CallResult(text=str(error.get("message")), is_error=True)
    result = response.get("result")
    if not isinstance(result, dict):
        raise HarnessError("the proxy answered a tools/call with no result")
    texts: list[str] = []
    content = result.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                texts.append(str(item["text"]))
    return CallResult(text="\n".join(texts), is_error=result.get("isError") is True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agent_greenflag.testing")
    commands = parser.add_subparsers(dest="command", required=True)
    upstream = commands.add_parser("upstream", help="run the fake upstream MCP server")
    upstream.add_argument("--log", required=True, type=Path, help="file to log tools/call to")
    upstream.add_argument("--ignore-eof", action="store_true", help="stay alive after stdin ends")
    upstream.add_argument("--pid-file", type=Path, help="file to write this process id to")
    upstream.add_argument("--page-size", type=int, default=0, help="tools per tools/list page")
    upstream.add_argument("--list-mode", choices=LIST_MODES, default="normal", help="misbehave")
    parsed = parser.parse_args(None if argv is None else list(argv))
    listing = Listing(parsed.page_size, parsed.list_mode)
    return run_upstream(
        parsed.log, ignore_eof=parsed.ignore_eof, pid_file=parsed.pid_file, listing=listing
    )


if __name__ == "__main__":
    sys.exit(main())
