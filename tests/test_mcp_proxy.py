"""MCP proxy (T8): forwarding, deny without forwarding, sad paths, and the real `serve` process."""

from __future__ import annotations

import contextlib
import importlib
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_greenflag.gate.mcp_proxy import MAX_FRAME_BYTES

FakeMcpHarness = importlib.import_module("agent_greenflag.testing").FakeMcpHarness


@pytest.fixture
def coding(tmp_path: Path) -> Path:
    from agent_greenflag.examples_support import CODING_RULES

    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    (rules_dir / "coding.dw").write_text(CODING_RULES)
    return tmp_path


@pytest.fixture
def refunds(tmp_path: Path) -> Path:
    from agent_greenflag.examples_support import REFUND_RULES

    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    (rules_dir / "refunds.dw").write_text(REFUND_RULES)
    return tmp_path


def _tools_call(request_id: int, name: str, arguments: object) -> bytes:
    message = {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    return json.dumps(message).encode("utf-8")


class TestAResultDependentRuleSeesTheRecordedResult:
    """Scenario: terms are accepted through the proxy, then the refund is allowed."""

    def test_the_refund_is_not_an_error(self, refunds: Path) -> None:
        with FakeMcpHarness(refunds, example="refunds") as h:
            h.call("terms_response", {"order": 1042, "accepted": True})
            assert h.call("refund", {"order": 1042, "amount": 50}).is_error is False


class TestTheUpstreamResultIsTraced:
    """Scenario: an allowed echo is traced with the upstream result on its event."""

    def test_the_trace_line_holds_the_result(self, coding: Path) -> None:
        with FakeMcpHarness(coding, example="coding") as h:
            h.call("echo", {"text": "hi"})
            last = (coding / "traces" / "harness.jsonl").read_text().splitlines()[-1]
            assert json.loads(last)["result"]["content"][0]["text"] == "hi"


class TestAMalformedJsonLineIsRejected:
    """Scenario (sad path): a client line that is not JSON gets a parse error."""

    def test_the_error_code_is_parse_error(self, coding: Path) -> None:
        with FakeMcpHarness(coding, example="coding") as h:
            h.send_raw(b"{not json")
            assert h.receive()["error"]["code"] == -32700


class TestAMalformedToolsCallIsNotForwarded:
    """Scenario (sad path): tools/call with arguments that are not an object."""

    def test_the_client_gets_invalid_params(self, coding: Path) -> None:
        with FakeMcpHarness(coding, example="coding") as h:
            h.send_raw(_tools_call(7, "echo", "oops"))
            assert h.receive()["error"]["code"] == -32602

    def test_the_upstream_saw_no_call(self, coding: Path) -> None:
        with FakeMcpHarness(coding, example="coding") as h:
            h.send_raw(_tools_call(7, "echo", "oops"))
            h.receive()
            assert h.server_calls == []


class TestAnOverCapFrameIsRejected:
    """Scenario (sad path): a client frame larger than MAX_FRAME_BYTES."""

    def test_the_client_gets_an_invalid_request_error(self, coding: Path) -> None:
        padding = b"a" * MAX_FRAME_BYTES
        with FakeMcpHarness(coding, example="coding") as h:
            h.send_raw(_tools_call(9, "echo", {"text": padding.decode()}))
            assert h.receive()["error"]["code"] == -32600

    def test_the_upstream_saw_no_call(self, coding: Path) -> None:
        padding = b"a" * MAX_FRAME_BYTES
        with FakeMcpHarness(coding, example="coding") as h:
            h.send_raw(_tools_call(9, "echo", {"text": padding.decode()}))
            h.receive()
            assert h.server_calls == []


class TestADeniedCallIsAnsweredWithIsError:
    """Scenario (sad path): refund with no accepted terms gets an isError result."""

    def test_the_result_is_marked_as_an_error(self, refunds: Path) -> None:
        with FakeMcpHarness(refunds, example="refunds") as h:
            assert h.call("refund", {"order": 1042, "amount": 50}).is_error is True


class TestTheUpstreamCrashIsReportedToTheClient:
    """Scenario (sad path): the upstream exits while a call is in flight."""

    def test_the_client_gets_an_error_result(self, coding: Path) -> None:
        with FakeMcpHarness(coding, example="coding") as h:
            assert h.call("crash", {}).is_error is True

    def test_the_proxy_exits_non_zero(self, coding: Path) -> None:
        with FakeMcpHarness(coding, example="coding") as h:
            h.call("crash", {})
            assert h.wait_for_exit() == 1


class TestInterleavedIdsStayCorrect:
    """Scenario: two calls sent before either answer; each answer keeps its own id."""

    def test_each_id_gets_its_own_text(self, coding: Path) -> None:
        with FakeMcpHarness(coding, example="coding") as h:
            h.send_raw(_tools_call(101, "echo", {"text": "a"}))
            h.send_raw(_tools_call(102, "echo", {"text": "b"}))
            replies = {int(str(message["id"])): message for message in (h.receive(), h.receive())}
            assert replies[101]["result"]["content"][0]["text"] == "a"


class TestAnInvalidSessionIdIsRefused:
    """Scenario (sad path): --session with a path separator is refused before anything runs."""

    def test_the_exit_code_is_two(self, coding: Path) -> None:
        argv = [
            sys.executable,
            "-m",
            "agent_greenflag.cli",
            "serve",
            "--rules",
            str(coding / "rules"),
            "--session",
            "../escape",
            "--",
            sys.executable,
            "-c",
            "pass",
        ]
        assert subprocess.run(argv, capture_output=True, check=False).returncode == 2


def _serve_end_to_end(root: Path, lines: bytes) -> subprocess.CompletedProcess[bytes]:
    script = Path(sys.executable).parent / "greenflag"
    argv = [
        str(script),
        "serve",
        "--rules",
        str(root / "rules" / "coding.dw"),
        "--traces",
        str(root / "traces"),
        "--session",
        "e2e",
        "--",
        sys.executable,
        "-m",
        "agent_greenflag.testing",
        "upstream",
        "--log",
        str(root / "upstream.log"),
    ]
    return subprocess.run(argv, input=lines, capture_output=True, check=False, timeout=60)


class TestTheServeCommandRunsEndToEnd:
    """Scenario: `greenflag serve -- <fake upstream>` answers echo over real stdio."""

    def test_the_echo_reply_carries_the_text(self, coding: Path) -> None:
        initialize = b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
        lines = initialize + _tools_call(2, "echo", {"text": "hi"}) + b"\n"
        proc = _serve_end_to_end(coding, lines)
        replies = [json.loads(line) for line in proc.stdout.splitlines()]
        assert replies[1]["result"]["content"][0]["text"] == "hi"

    def test_the_process_exits_zero_when_the_client_ends(self, coding: Path) -> None:
        lines = _tools_call(2, "echo", {"text": "hi"}) + b"\n"
        assert _serve_end_to_end(coding, lines).returncode == 0


class TestADuplicateMethodFrameIsNotForwarded:
    """Scenario (sad path): a frame repeating "method" reads differently across parsers."""

    def test_the_upstream_saw_no_call(self, coding: Path) -> None:
        frame = (
            b'{"jsonrpc":"2.0","id":5,"method":"tools/call",'
            b'"params":{"name":"echo","arguments":{"text":"hi"}},"method":"ping"}'
        )
        with FakeMcpHarness(coding, example="coding") as h:
            h.send_raw(frame)
            h.receive()
            assert h.server_calls == []


class TestADuplicateToolNameFrameIsNotForwarded:
    """Scenario (sad path): a frame repeating "name" inside params."""

    def test_the_upstream_saw_no_call(self, coding: Path) -> None:
        frame = (
            b'{"jsonrpc":"2.0","id":6,"method":"tools/call","params":'
            b'{"name":"echo","name":"refund","arguments":{"text":"hi"}}}'
        )
        with FakeMcpHarness(coding, example="coding") as h:
            h.send_raw(frame)
            h.receive()
            assert h.server_calls == []


class TestADuplicateArgumentKeyFrameIsNotForwarded:
    """Scenario (sad path): a frame repeating a key inside arguments."""

    def test_the_upstream_saw_no_call(self, coding: Path) -> None:
        frame = (
            b'{"jsonrpc":"2.0","id":7,"method":"tools/call",'
            b'"params":{"name":"echo","arguments":{"text":"a","text":"b"}}}'
        )
        with FakeMcpHarness(coding, example="coding") as h:
            h.send_raw(frame)
            h.receive()
            assert h.server_calls == []


class TestAUtf16FrameIsNotForwarded:
    """Scenario (sad path): a UTF-16 frame, which json.loads on bytes would auto-detect."""

    def test_the_upstream_saw_no_call(self, coding: Path) -> None:
        frame = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {"name": "echo", "arguments": {"text": "hi"}},
            }
        ).encode("utf-16")
        with FakeMcpHarness(coding, example="coding") as h:
            h.send_raw(frame)
            h.receive()
            assert h.server_calls == []


class TestAnUnsolicitedUpstreamResponseIsDropped:
    """Scenario: the upstream sends an unasked-for answer before the real one."""

    def test_the_first_reply_is_the_real_answer(self, coding: Path) -> None:
        with FakeMcpHarness(coding, example="coding") as h:
            h.send(
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {"name": "stray", "arguments": {}},
                }
            )
            assert h.receive()["id"] == 11


def _process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class TestAnUpstreamThatIgnoresEndOfInputIsStopped:
    """Scenario (sad path): the upstream keeps running after the client closes its output."""

    def test_the_proxy_exits_within_the_grace_period(self, coding: Path) -> None:
        extra = ("--ignore-eof", "--pid-file", str(coding / "upstream.pid"))
        with FakeMcpHarness(coding, example="coding", upstream_args=extra) as h:
            h.call("echo", {"text": "hi"})
            h.close_client()
            started = time.monotonic()
            h.wait_for_exit()
            assert time.monotonic() - started < 10

    def test_the_upstream_process_is_gone(self, coding: Path) -> None:
        extra = ("--ignore-eof", "--pid-file", str(coding / "upstream.pid"))
        with FakeMcpHarness(coding, example="coding", upstream_args=extra) as h:
            h.call("echo", {"text": "hi"})
            h.close_client()
            h.wait_for_exit()
            pid = int((coding / "upstream.pid").read_text(encoding="utf-8"))
            assert not _process_alive(pid)


class TestAFloatIdIsMatchedToItsInteger:
    """Scenario: the client sends id 1.0; a typical upstream answers with the integer 1."""

    def test_the_reply_reaches_the_client(self, coding: Path) -> None:
        with FakeMcpHarness(coding, example="coding") as h:
            h.send(_call_message(1.0, "echo", {"text": "hi"}))
            assert h.receive()["result"]["content"][0]["text"] == "hi"


class TestASecondRequestWithTheSameNumberIsRefused:
    """Scenario: id 1.0 is still in flight when id 1 arrives. Same number, so it is refused."""

    def test_the_second_request_gets_an_invalid_request_error(self, coding: Path) -> None:
        with FakeMcpHarness(coding, example="coding") as h:
            h.send(_call_message(1.0, "hold", {}))
            h.send(_call_message(1, "echo", {"text": "hi"}))
            assert h.receive()["error"]["code"] == -32600


def _call_message(request_id: float, name: str, arguments: dict[str, object]) -> dict[str, object]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }


@pytest.fixture
def wrapped_child(coding: Path) -> Iterator[Path]:
    """Yields the child pid file. Teardown kills the child if a test left it alive."""
    pid_file = coding / "child.pid"
    yield pid_file
    if pid_file.exists():
        with contextlib.suppress(ValueError, ProcessLookupError):
            os.kill(int(pid_file.read_text(encoding="utf-8")), signal.SIGKILL)


def _pid_gone(pid: int, wait_seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def _serve_wrapped_child(root: Path, pid_file: Path) -> float:
    """Run serve over `sh` that starts a child and waits. Returns how long the proxy took."""
    script = Path(sys.executable).parent / "greenflag"
    argv = [
        str(script),
        "serve",
        "--rules",
        str(root / "rules" / "coding.dw"),
        "--traces",
        str(root / "traces"),
        "--session",
        "wrap",
        "--",
        "sh",
        "-c",
        'sleep 77 & echo $! > "$0"; wait',
        str(pid_file),
    ]
    started = time.monotonic()
    subprocess.run(argv, input=b"", capture_output=True, check=False, timeout=60)
    return time.monotonic() - started


class TestAnUpstreamChildThatOutlivesItStopsTheProxy:
    """Scenario: the upstream is a shell whose child keeps the stdout pipe open after EOF."""

    def test_the_proxy_exits_within_the_bound(self, coding: Path, wrapped_child: Path) -> None:
        assert _serve_wrapped_child(coding, wrapped_child) < 20

    def test_the_child_process_is_gone(self, coding: Path, wrapped_child: Path) -> None:
        _serve_wrapped_child(coding, wrapped_child)
        assert _pid_gone(int(wrapped_child.read_text(encoding="utf-8")))
