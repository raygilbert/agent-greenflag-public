"""List a live MCP server's tools over stdio. Never calls a tool.

The server is started from the exact argv the user gave (no shell), so nothing is interpolated.
The client sends initialize, notifications/initialized, then tools/list until a page has no
nextCursor, and closes the server: end of input, then terminate, then kill. Every wait shares one
deadline (--timeout), each reply line is at most MAX_REPLY_BYTES and at most MAX_PAGES pages are
read. A malformed reply, a repeated cursor, an error answer, an early exit or the deadline ends the
run with DiscoverError (exit 2). Server requests are refused (ping is answered); notifications
and the server's stderr are ignored.
"""

from __future__ import annotations

import contextlib
import json
import queue
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from typing import IO

from agent_greenflag.prove.discover.diagnostics import DiscoverError
from agent_greenflag.prove.discover.source_io import JsonValue
from agent_greenflag.prove.discover.sources import Collector, add_mcp_page

PROTOCOL_VERSION = "2025-06-18"
MAX_REPLY_BYTES = 4 * 1024 * 1024
MAX_PAGES = 100
CLOSE_WAIT_SECONDS = 2.0
METHOD_NOT_FOUND = -32601
CLIENT_NAME = "greenflag-discover"


def from_live_mcp(command: Sequence[str], timeout: float) -> Collector:
    """The tools of the server that `command` starts. Raises DiscoverError on any failure."""
    label = f"mcp:{command[0]}"
    try:
        process = subprocess.Popen(
            list(command),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError as err:
        raise DiscoverError(f"cannot start {command[0]!r}: {err.strerror or err}") from err
    client = _Client(process, time.monotonic() + timeout, timeout)
    try:
        _initialize(client)
        return _list_tools(client, label)
    finally:
        client.close()


def _initialize(client: _Client) -> None:
    result = client.request(
        "initialize",
        {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": CLIENT_NAME, "version": "0"},
        },
    )
    if not isinstance(result.get("protocolVersion"), str):
        raise DiscoverError("the server's initialize answer has no protocolVersion")
    capabilities = result.get("capabilities")
    if not isinstance(capabilities, Mapping) or "tools" not in capabilities:
        raise DiscoverError("the server does not offer tools (no tools capability)")
    client.notify("notifications/initialized")


def _list_tools(client: _Client, label: str) -> Collector:
    collector = Collector()
    cursor: str | None = None
    seen: set[str] = set()
    for page in range(MAX_PAGES):
        params: dict[str, JsonValue] = {} if cursor is None else {"cursor": cursor}
        result = client.request("tools/list", params)
        add_mcp_page(collector, label, f"/pages/{page}", result, is_last=False)
        next_cursor = result.get("nextCursor")
        if next_cursor is None:
            return collector
        if not isinstance(next_cursor, str):
            raise DiscoverError("tools/list answered a nextCursor that is not a string")
        if next_cursor in seen:
            raise DiscoverError(f"tools/list repeated the cursor {next_cursor[:40]!r}")
        seen.add(next_cursor)
        cursor = next_cursor
    raise DiscoverError(f"tools/list still had more after {MAX_PAGES} pages")


class _Client:
    def __init__(self, process: subprocess.Popen[bytes], deadline: float, timeout: float) -> None:
        self._process = process
        self._deadline = deadline
        self._timeout = timeout
        self._next_id = 0
        self._lines: queue.Queue[bytes | None | DiscoverError] = queue.Queue()
        assert process.stdin is not None
        assert process.stdout is not None
        self._stdin: IO[bytes] = process.stdin
        reader = threading.Thread(target=self._read, args=(process.stdout,), daemon=True)
        reader.start()

    def request(self, method: str, params: Mapping[str, JsonValue]) -> Mapping[str, JsonValue]:
        self._next_id += 1
        request_id = self._next_id
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": dict(params)})
        while True:
            message = self._receive(method)
            if "method" in message:
                self._answer_server(message)
                continue
            if message.get("id") != request_id:
                continue
            if "error" in message:
                error = message["error"]
                text = error.get("message") if isinstance(error, Mapping) else None
                raise DiscoverError(f"the server answered {method} with an error: {text!r}")
            result = message.get("result")
            if not isinstance(result, Mapping):
                raise DiscoverError(f"the server's {method} answer has no result object")
            return result

    def notify(self, method: str) -> None:
        self._send({"jsonrpc": "2.0", "method": method})

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._stdin.close()
        try:
            self._process.wait(CLOSE_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            self._process.terminate()
            try:
                self._process.wait(CLOSE_WAIT_SECONDS)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()

    def _answer_server(self, message: Mapping[str, JsonValue]) -> None:
        if "id" not in message:
            return  # a notification
        request_id = message["id"]
        if message.get("method") == "ping":
            self._send({"jsonrpc": "2.0", "id": request_id, "result": {}})
            return
        error = {"code": METHOD_NOT_FOUND, "message": "greenflag discover only lists tools"}
        self._send({"jsonrpc": "2.0", "id": request_id, "error": error})

    def _send(self, message: Mapping[str, JsonValue]) -> None:
        try:
            self._stdin.write(json.dumps(message).encode("utf-8") + b"\n")
            self._stdin.flush()
        except OSError as err:
            raise DiscoverError(f"the server stopped reading ({err.strerror or err})") from err

    def _receive(self, method: str) -> Mapping[str, JsonValue]:
        remaining = self._deadline - time.monotonic()
        try:
            line = self._lines.get(timeout=max(remaining, 0.0))
        except queue.Empty:
            raise DiscoverError(
                f"no answer to {method} within {self._timeout:g} s (--timeout)"
            ) from None
        if isinstance(line, DiscoverError):
            raise line
        if line is None:
            code = self._process.poll()
            ended = "" if code is None else f" (exit code {code})"
            raise DiscoverError(f"the server closed its output before answering {method}{ended}")
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            raise DiscoverError(
                f"the server sent a reply that is not JSON while {method} waited"
            ) from None
        if not isinstance(message, Mapping):
            raise DiscoverError(
                f"the server sent a reply that is not a JSON object while {method} waited"
            )
        return message

    def _read(self, stream: IO[bytes]) -> None:
        while True:
            try:
                line = stream.readline(MAX_REPLY_BYTES + 1)
            except (OSError, ValueError):
                self._lines.put(None)
                return
            if not line:
                self._lines.put(None)
                return
            if len(line) > MAX_REPLY_BYTES:
                self._lines.put(DiscoverError(f"a reply is over {MAX_REPLY_BYTES} bytes"))
                return
            if line.strip():
                self._lines.put(line)
