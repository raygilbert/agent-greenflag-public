"""MCP stdio proxy adapter: one MCP client, one upstream MCP server, the gate in between.

`greenflag serve [--rules PATH] [--traces DIR] [--session ID] -- <upstream command...>` starts the
upstream command, then forwards JSON-RPC between the client (our stdin and stdout) and the
upstream (its stdin and stdout). Each `tools/call` request is decided by the gate before it is
forwarded. Every other message is forwarded too. Both directions are parsed strictly and forwarded
as re-serialised JSON of that same parsed message, so what is inspected is what is forwarded.

Protocol, checked online on 2026-12-03 (https://modelcontextprotocol.io/specification/2025-06-18):
- stdio transport: one JSON-RPC message per line, UTF-8, no embedded newlines.
- A tool that refuses or fails returns a normal result with "isError": true. Protocol errors
  (malformed params, unknown method) are JSON-RPC error responses.

Decisions:
- A denied call is never written to the upstream. The client gets a result with isError true and
  the verdict reason as its text (e.g. "Denied by refund-needs-terms: ...").
- An allowed call is traced before it is forwarded, so a rule that looks back sees it.
- The upstream response is recorded on that trace event before it is forwarded to the client. The
  client cannot send its next call before it has this response, so the next decision sees it.
  The recorded value is the result's structuredContent when that is an object, else the whole
  result; a JSON-RPC error is recorded as {"error": ...}. Text content is not recorded.
- Locks: _decide_lock serializes client-side decisions and their upstream writes. _inflight_lock
  guards the in-flight table and is never held across I/O, so the upstream reader can always take
  it while a write is blocked. _client_lock serializes writes to the client. The trace file is
  guarded by session_lock, shared with the hook.
- Fail closed: a malformed tools/call, a duplicate in-flight id, a gate error, or a trace failure
  is answered without forwarding. A result that cannot be recorded is answered with isError.
- Frames are capped at MAX_FRAME_BYTES. An over-cap client frame is discarded and answered with a
  JSON-RPC error. An over-cap or invalid upstream frame ends the proxy: the upstream is killed and
  every pending request gets an error.
- The rules file is loaded once at start, not per call.
- Strict parsing: a frame must be UTF-8 text (so UTF-16 or UTF-32 is refused), a JSON object at
  every level must have no duplicate key (parsers disagree on which copy wins), and NaN or
  Infinity are refused. Refused frames are never forwarded.
- An upstream response whose id is not in flight is dropped, never forwarded. Upstream requests
  and notifications are forwarded.
- After the client closes its output, the upstream gets _UPSTREAM_GRACE_SECONDS to exit. Then it
  is terminated, then killed. The proxy then exits with FAILURE_EXIT.

This module is an adapter. Only agent_greenflag.cli imports it.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, NoReturn

from agent_greenflag.engine import RuleEngine
from agent_greenflag.engine.validation import StrictLoader
from agent_greenflag.gate.core import Gate, _utc_now
from agent_greenflag.gate.session import (
    SessionError,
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
from agent_greenflag.traces import TraceReader
from agent_greenflag.workspace import DEFAULT_RULES, DEFAULT_TRACES

MAX_FRAME_BYTES = 1 << 20
USAGE_EXIT = 2
FAILURE_EXIT = 1
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
TOOL_CALL_METHOD = "tools/call"
_CHUNK_BYTES = 1 << 16
_UPSTREAM_GRACE_SECONDS = 5.0


class _Malformed(Exception):
    """A client or upstream message that cannot be used. Carries the JSON-RPC error code."""

    def __init__(self, code: int, text: str) -> None:
        super().__init__(text)
        self.code = code


class _FrameTooLarge(Exception):
    """A frame longer than MAX_FRAME_BYTES. Its remaining bytes were discarded."""


class _DuplicateKey(ValueError):
    """A JSON object repeats a key. The message names the key."""


@dataclass(frozen=True, slots=True)
class _Pending:
    """A client request sent to the upstream and not yet answered. seq is set for tools/call."""

    request_id: object
    seq: int | None


@dataclass(frozen=True, slots=True)
class _ServeOptions:
    rules: Path
    traces: Path
    session: str | None
    upstream: tuple[str, ...]
    strict: Path | None = None


def run_serve(argv: Sequence[str], *, loader: StrictLoader | None = None) -> int:
    """Run `greenflag serve` with the arguments after `serve`. Returns the process exit code."""
    args = list(argv)
    if "--" not in args:
        return _fail("expected `--` before the upstream command", USAGE_EXIT)
    split = args.index("--")
    upstream = tuple(args[split + 1 :])
    if not upstream:
        return _fail("no upstream command after `--`", USAGE_EXIT)
    try:
        options = _parse_options(args[:split], upstream)
    except SystemExit as exit_request:  # argparse has already printed its usage error
        return exit_request.code if isinstance(exit_request.code, int) else USAGE_EXIT
    return _start(options, loader)


def _parse_options(options_argv: Sequence[str], upstream: tuple[str, ...]) -> _ServeOptions:
    parser = argparse.ArgumentParser(
        prog="greenflag serve",
        usage="greenflag serve [--rules PATH] [--traces DIR] [--session ID] -- COMMAND...",
        description="Forward one MCP client to one upstream MCP server through the gate.",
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
    parser.add_argument(
        "--session",
        default=None,
        help="session id, 1 to 64 letters, digits, '_' or '-' (default: a generated id)",
    )
    parser.add_argument("--strict", type=Path)
    parsed = parser.parse_args(list(options_argv))
    return _ServeOptions(
        strict=parsed.strict,
        rules=Path(parsed.rules),
        traces=Path(parsed.traces),
        session=parsed.session,
        upstream=upstream,
    )


def _start(options: _ServeOptions, loader: StrictLoader | None = None) -> int:
    try:
        session = _session_of(options.session)
        engine: RuleEngine = (
            strict_engine(options.rules, options.strict, loader)
            if options.strict
            else load_engine(options.rules)
        )
        ensure_folder(options.traces)
    except SessionError as err:
        return _fail(str(err), USAGE_EXIT)
    try:
        upstream = subprocess.Popen(
            list(options.upstream),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            start_new_session=True,  # upstream leads its own group, so the whole group can stop
        )
    except OSError as err:
        return _fail(
            f"cannot start upstream server {options.upstream[0]!r}: {err.strerror}", FAILURE_EXIT
        )
    proxy = McpProxy(
        engine=engine,
        traces=options.traces,
        session=session,
        upstream=upstream,
        client_in=sys.stdin.buffer,
        client_out=sys.stdout.buffer,
    )
    return _exit_now(proxy.run())


def _exit_now(code: int) -> NoReturn:
    # The client reader is a daemon thread that may still be blocked on stdin. If the interpreter
    # shuts down while it holds the stdin lock, CPython aborts (SIGABRT) instead of exiting with
    # `code`. Flush the output first, then exit without running shutdown.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def _session_of(value: str | None) -> str:
    if value is None:
        return f"serve-{secrets.token_hex(8)}"
    return check_session_id(value)


def _fail(message: str, code: int) -> int:
    print(f"greenflag serve: {message}", file=sys.stderr)
    return code


class McpProxy:
    """Forwards one client to one upstream, deciding each tools/call with the gate."""

    def __init__(
        self,
        *,
        engine: RuleEngine,
        traces: Path,
        session: str,
        upstream: subprocess.Popen[bytes],
        client_in: IO[bytes],
        client_out: IO[bytes],
    ) -> None:
        if upstream.stdin is None or upstream.stdout is None:
            raise ValueError("the upstream process needs stdin and stdout pipes")
        self._engine = engine
        self._gate = Gate(engine, trace_path=trace_path(traces, session), session=session)
        self._traces = traces
        self._session = session
        # Both the client and upstream threads read through it, always under the session lock.
        self._reader = TraceReader(trace_path(traces, session))
        self._upstream = upstream
        self._to_upstream: IO[bytes] = upstream.stdin
        self._from_upstream: IO[bytes] = upstream.stdout
        self._client_in = client_in
        self._client_out = client_out
        self._decide_lock = threading.Lock()
        self._inflight_lock = threading.Lock()
        self._client_lock = threading.Lock()
        self._stop_lock = threading.Lock()
        self._inflight: dict[str, _Pending] = {}
        self._upstream_gone = False
        self._forced = False
        self._upstream_reader = threading.Thread(
            target=self._upstream_loop, name="proxy-upstream", daemon=True
        )
        self._client_closed = threading.Event()
        self._done = threading.Event()
        self._exit_code = FAILURE_EXIT

    def run(self) -> int:
        """Serve the client until the upstream ends. Returns the process exit code."""
        client = threading.Thread(target=self._client_loop, name="proxy-client", daemon=True)
        client.start()
        self._upstream_reader.start()
        self._done.wait()
        self._release_upstream()
        return self._exit_code

    # Client direction: one reader thread.

    def _client_loop(self) -> None:
        try:
            self._serve_client_frames()
        except Exception as err:
            failure = f"greenflag serve: client stream failed: {type(err).__name__}"
            self._stop(FAILURE_EXIT, failure)
            return
        self._client_closed.set()
        self._close_to_upstream()
        reaper = threading.Thread(target=self._reap_after_client_closed, daemon=True)
        reaper.start()

    def _reap_after_client_closed(self) -> None:
        """Stop the upstream group once the client has gone. Stops the proxy without pipe EOF.

        A child of the upstream can keep the stdout pipe open after the upstream itself exits. So
        the proxy does not wait for EOF here: once the leader is reaped it signals the group and
        stops.
        """
        try:
            code = self._upstream.wait(timeout=_UPSTREAM_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            self._forced = True
            _note("greenflag serve: upstream ignored end of input; stopping it")
            self._terminate_group()
            self._signal_group(signal.SIGKILL)  # children that outlived the leader
            self._stop(FAILURE_EXIT, None)
            return
        self._upstream_reader.join(timeout=_UPSTREAM_GRACE_SECONDS)
        self._signal_group(signal.SIGKILL)
        self._stop(code, None)

    def _terminate_group(self) -> None:
        self._signal_group(signal.SIGTERM)
        try:
            self._upstream.wait(timeout=_UPSTREAM_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            self._signal_group(signal.SIGKILL)
            self._upstream.wait()

    def _signal_group(self, sig: signal.Signals) -> None:
        """Send sig to the upstream's process group. A group with no members is not an error."""
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self._upstream.pid, sig)

    def _serve_client_frames(self) -> None:
        while True:
            try:
                body = _read_frame(self._client_in)
            except _FrameTooLarge:
                too_large = f"message exceeds {MAX_FRAME_BYTES} bytes, not forwarded"
                self._reply_error(None, INVALID_REQUEST, too_large)
                continue
            if body is None:
                return
            self._handle_client_frame(body)

    def _handle_client_frame(self, body: bytes) -> None:
        try:
            message, wire = _decode_frame(body)
        except _Malformed as err:
            self._reply_error(None, err.code, str(err))
            return
        method = message.get("method")
        if method is None and ("result" in message or "error" in message):
            self._write_upstream(wire)  # the client answering a request the upstream made
            return
        if not isinstance(method, str):
            self._reply_error(None, INVALID_REQUEST, "message needs a string method")
            return
        if method == TOOL_CALL_METHOD:
            self._handle_tool_call(wire, message)
        elif "id" in message:
            self._handle_plain_request(wire, message["id"])
        else:
            self._write_upstream(wire)  # notification: no reply expected

    def _handle_tool_call(self, body: bytes, message: Mapping[str, object]) -> None:
        if "id" not in message:
            _note("greenflag serve: dropped a tools/call notification: it has no id to answer")
            return
        request_id = message["id"]
        if not _is_request_id(request_id):
            self._reply_error(None, INVALID_REQUEST, "tools/call id must be a string or a number")
            return
        try:
            call = _call_of(message)
        except _Malformed as err:
            self._reply_error(request_id, err.code, str(err))
            return
        key = _key(request_id)
        with self._decide_lock:
            if self._in_flight(key):
                self._reply_error(None, INVALID_REQUEST, "request id is already in flight")
                return
            verdict, seq = self._decide(call)
            if seq is None or not verdict.allowed:
                self._reply(_tool_result(request_id, verdict.reason, is_error=True))
                return
            self._send_request(key, body, _Pending(request_id=request_id, seq=seq))

    def _handle_plain_request(self, body: bytes, request_id: object) -> None:
        if not _is_request_id(request_id):
            self._reply_error(None, INVALID_REQUEST, "request id must be a string or a number")
            return
        key = _key(request_id)
        with self._decide_lock:
            if self._in_flight(key):
                self._reply_error(None, INVALID_REQUEST, "request id is already in flight")
                return
            self._send_request(key, body, _Pending(request_id=request_id, seq=None))

    def _decide(self, call: Call) -> tuple[Verdict, int | None]:
        """Decide and trace one call under the session lock. Returns the trace seq when allowed."""
        path = trace_path(self._traces, self._session)
        try:
            with session_lock(self._traces, self._session):
                history = read_history(path, self._reader)
                seq = len(history)
                verdict = self._gate.decide(history, call, seq=seq)
        except SessionError as err:
            return Verdict(allowed=False, rule_ids=(), reason=f"denied: {err}"), None
        except Exception as err:
            reason = f"denied: gate error: {type(err).__name__}"
            return Verdict(allowed=False, rule_ids=(), reason=reason), None
        return verdict, seq

    def _send_request(self, key: str, body: bytes, pending: _Pending) -> None:
        """Track a request, then forward it. The caller holds _decide_lock."""
        if not self._track(key, pending):
            self._reply_failure(pending, "greenflag serve: upstream MCP server is not running")
            return
        if not self._write_upstream(body):
            failed = self._take(key)
            if failed is not None:
                self._reply_failure(failed, "greenflag serve: upstream MCP server is not running")

    def _write_upstream(self, body: bytes) -> bool:
        try:
            self._to_upstream.write(body + b"\n")
            self._to_upstream.flush()
        except (OSError, ValueError):
            return False
        return True

    def _close_to_upstream(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            self._to_upstream.close()

    # Upstream direction: one reader thread.

    def _upstream_loop(self) -> None:
        try:
            problem = self._pump_upstream()
        except Exception as err:
            problem = f"internal error: {type(err).__name__}"
        if problem is not None:
            self._signal_group(signal.SIGKILL)
        code = self._upstream.wait()
        if problem is None and self._client_closed.is_set():
            self._stop(FAILURE_EXIT if self._forced else code, None)
            return
        if problem is None:
            problem = f"upstream MCP server exited with code {code} while the client was connected"
        self._abort(problem)

    def _pump_upstream(self) -> str | None:
        while True:
            try:
                body = _read_frame(self._from_upstream)
            except _FrameTooLarge:
                return f"upstream message exceeds {MAX_FRAME_BYTES} bytes"
            if body is None:
                return None
            try:
                self._route_upstream(body)
            except _Malformed as err:
                return f"upstream sent an invalid message: {err}"

    def _route_upstream(self, body: bytes) -> None:
        message, wire = _decode_frame(body)
        is_response = "method" not in message and ("result" in message or "error" in message)
        if not is_response:
            self._send_client(wire)  # a request or notification from the upstream
            return
        request_id = message.get("id")
        pending = self._take(_key(request_id)) if _is_request_id(request_id) else None
        if pending is None:
            _note("greenflag serve: dropped an upstream response to no request in flight")
            return
        if pending.seq is None:
            self._send_client(wire)
            return
        try:
            self._trace_result(pending.seq, _trace_value(message), _outcome(message))
        except SessionError as err:
            self._reply_failure(pending, f"greenflag serve: {err}")
            return
        self._send_client(wire)

    def _trace_result(self, seq: int, value: object, outcome: str) -> None:
        path = trace_path(self._traces, self._session)
        with session_lock(self._traces, self._session):
            history = read_history(path, self._reader)
            event = next((event for event in reversed(history) if event.seq == seq), None)
            if event is None or event.completed:
                raise SessionError("no trace event awaits this result")
            record_result(path, event, value, _utc_now(), outcome=outcome, engine=self._engine)

    def _abort(self, reason: str) -> None:
        with self._inflight_lock:
            self._upstream_gone = True
            orphans = list(self._inflight.values())
            self._inflight.clear()
        for pending in orphans:
            self._reply_failure(pending, f"greenflag serve: {reason}")
        self._stop(FAILURE_EXIT, f"greenflag serve: {reason}")

    def _release_upstream(self) -> None:
        self._close_to_upstream()
        try:
            self._upstream.wait(timeout=_UPSTREAM_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            self._signal_group(signal.SIGKILL)
            self._upstream.wait()
        self._signal_group(signal.SIGKILL)

    def _stop(self, code: int, message: str | None) -> None:
        with self._stop_lock:
            if self._done.is_set():
                return
            self._exit_code = code
            self._done.set()
        if message is not None:
            _note(message)

    # In-flight table, guarded by _inflight_lock.

    def _in_flight(self, key: str) -> bool:
        with self._inflight_lock:
            return key in self._inflight

    def _track(self, key: str, pending: _Pending) -> bool:
        with self._inflight_lock:
            if self._upstream_gone or key in self._inflight:
                return False
            self._inflight[key] = pending
            return True

    def _take(self, key: str) -> _Pending | None:
        with self._inflight_lock:
            return self._inflight.pop(key, None)

    # Replies to the client.

    def _reply(self, message: Mapping[str, object]) -> None:
        self._send_client(json.dumps(message).encode("utf-8"))

    def _reply_error(self, request_id: object, code: int, text: str) -> None:
        error = {"code": code, "message": text}
        self._reply({"jsonrpc": "2.0", "id": request_id, "error": error})

    def _reply_failure(self, pending: _Pending, text: str) -> None:
        if pending.seq is None:
            self._reply_error(pending.request_id, INTERNAL_ERROR, text)
        else:
            self._reply(_tool_result(pending.request_id, text, is_error=True))

    def _send_client(self, body: bytes) -> None:
        with self._client_lock:
            try:
                self._client_out.write(body + b"\n")
                self._client_out.flush()
            except (OSError, ValueError):
                _note("greenflag serve: client closed before a reply could be sent")


def _read_frame(stream: IO[bytes]) -> bytes | None:
    """Return the next line without its newline, or None at end of stream.

    A line over MAX_FRAME_BYTES raises _FrameTooLarge. Its remaining bytes are discarded in
    chunks, so memory stays bounded.
    """
    line = stream.readline(MAX_FRAME_BYTES + 2)
    if not line:
        return None
    if line.endswith(b"\n"):
        body = line[:-1]
        if len(body) > MAX_FRAME_BYTES:
            raise _FrameTooLarge
        return body
    if len(line) > MAX_FRAME_BYTES:
        _discard_rest_of_line(stream)
        raise _FrameTooLarge
    return line  # the last line, with no newline, at end of stream


def _discard_rest_of_line(stream: IO[bytes]) -> None:
    while True:
        chunk = stream.readline(_CHUNK_BYTES)
        if not chunk or chunk.endswith(b"\n"):
            return


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKey(key)
        result[key] = value
    return result


def _decode_frame(body: bytes) -> tuple[dict[str, object], bytes]:
    """Parse one frame strictly. Returns the message and the bytes to forward.

    The gate inspects the returned message, and the forwarded bytes are re-serialised from that
    same message. The frame must be UTF-8 text; json.loads on the str (not the bytes) so no
    UTF-16 or UTF-32 guessing happens. A repeated key at any depth is refused.
    """
    try:
        text = body.decode("utf-8")
        parsed: object = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except _DuplicateKey as err:
        raise _Malformed(INVALID_REQUEST, f"duplicate key in JSON object: {err}") from err
    except (ValueError, RecursionError) as err:
        raise _Malformed(PARSE_ERROR, f"parse error: {err}") from err
    if not isinstance(parsed, dict):
        raise _Malformed(INVALID_REQUEST, "message must be a JSON object")
    try:
        wire = json.dumps(parsed, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, RecursionError) as err:
        raise _Malformed(PARSE_ERROR, f"message cannot be re-encoded: {err}") from err
    return parsed, wire.encode("ascii")


def _call_of(message: Mapping[str, object]) -> Call:
    params = message.get("params")
    if not isinstance(params, dict):
        raise _Malformed(INVALID_PARAMS, "tools/call params must be an object")
    name = params.get("name")
    if not isinstance(name, str) or not name:
        raise _Malformed(INVALID_PARAMS, "tools/call name must be a non-empty string")
    arguments = params.get("arguments", {})
    if not isinstance(arguments, dict):
        raise _Malformed(INVALID_PARAMS, "tools/call arguments must be an object")
    return Call(tool=name, args=arguments)


def _outcome(message: Mapping[str, object]) -> str:
    if "error" in message:
        return "failed"
    result = message.get("result")
    if not isinstance(result, dict):
        return "unknown"
    error = result.get("isError", False)
    if not isinstance(error, bool):
        return "unknown"
    return "failed" if error else "succeeded"


def _trace_value(message: Mapping[str, object]) -> object:
    if "error" in message:
        return {"error": message["error"]}
    result = message.get("result")
    if isinstance(result, dict):
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            return structured
    return result


def _tool_result(request_id: object, text: str, *, is_error: bool) -> dict[str, object]:
    content = [{"type": "text", "text": text}]
    return {"jsonrpc": "2.0", "id": request_id, "result": {"content": content, "isError": is_error}}


def _is_request_id(value: object) -> bool:
    if isinstance(value, bool):
        return False
    return isinstance(value, (str, int, float))


def _key(request_id: object) -> str:
    """Canonical in-flight key. An integral number keys as its integer, so 1 and 1.0 are one id."""
    if isinstance(request_id, float) and request_id.is_integer():
        request_id = int(request_id)
    return json.dumps(request_id, sort_keys=True)


def _note(text: str) -> None:
    print(text, file=sys.stderr)
