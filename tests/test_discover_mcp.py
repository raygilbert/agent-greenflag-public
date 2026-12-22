"""Issue 30: `greenflag discover --mcp` lists a live stdio server's tools and never calls one.

The server is the fake upstream from agent_greenflag.testing, paged or misbehaving on request.
Every run must end, with the server stopped, inside its time budget.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agent_greenflag.console_script import CONSOLE_SCRIPT
from agent_greenflag.prove.tool_model import FieldType, load_tools

RUN_LIMIT_SECONDS = 20


def _discover(
    tmp_path: Path, *server_args: str, timeout: str = "10"
) -> subprocess.CompletedProcess[str]:
    server = [
        sys.executable,
        "-m",
        "agent_greenflag.testing",
        "upstream",
        "--log",
        str(tmp_path / "calls.log"),
    ]
    return subprocess.run(
        [
            str(CONSOLE_SCRIPT),
            "discover",
            "--mcp",
            "--timeout",
            timeout,
            "--",
            *server,
            *server_args,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=RUN_LIMIT_SECONDS,
        check=False,
    )


def _tools(text: str, tmp_path: Path) -> dict[str, dict[str, FieldType]]:
    path = tmp_path / "generated.yaml"
    path.write_text(text)
    return {tool.name: dict(tool.args) for tool in load_tools(path).tools}


class TestPagedServer:
    """Scenario: two pages, every tool once, nothing executed."""

    def test_every_tool_appears_once_and_none_runs(self, tmp_path: Path) -> None:
        run = _discover(tmp_path, "--page-size", "2")
        assert (run.returncode, run.stderr) == (0, "")
        assert _tools(run.stdout, tmp_path) == {
            "crash": {},
            "echo": {"text": FieldType.STRING},
            "refund": {"order": FieldType.INTEGER, "amount": FieldType.NUMBER},
            "terms_response": {"order": FieldType.INTEGER, "accepted": FieldType.BOOLEAN},
        }
        assert not (tmp_path / "calls.log").exists()

    def test_out_writes_the_file(self, tmp_path: Path) -> None:
        server = [sys.executable, "-m", "agent_greenflag.testing", "upstream", "--log", "calls.log"]
        run = subprocess.run(
            [str(CONSOLE_SCRIPT), "discover", "--mcp", "--out", "tools.yaml", "--", *server],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=RUN_LIMIT_SECONDS,
            check=False,
        )
        assert run.returncode == 0
        assert [tool.name for tool in load_tools(tmp_path / "tools.yaml").tools] == [
            "crash",
            "echo",
            "refund",
            "terms_response",
        ]


class TestMisbehavingServer:
    """Scenario: a bad reply, a repeated cursor, an error or silence ends cleanly with exit 2."""

    @pytest.mark.parametrize(
        ("mode", "says"),
        [
            ("malformed", "not JSON"),
            ("repeat-cursor", "repeated the cursor 'page-1'"),
            ("error", "answered tools/list with an error"),
        ],
    )
    def test_a_bad_second_page_exits_two(self, tmp_path: Path, mode: str, says: str) -> None:
        run = _discover(tmp_path, "--page-size", "2", "--list-mode", mode)
        assert (run.returncode, run.stdout) == (2, "")
        assert says in run.stderr
        assert not (tmp_path / "calls.log").exists()

    def test_silence_times_out(self, tmp_path: Path) -> None:
        started = time.monotonic()
        run = _discover(tmp_path, "--list-mode", "silent", timeout="1")
        assert (run.returncode, run.stdout) == (2, "")
        assert "no answer to tools/list within 1 s" in run.stderr
        assert time.monotonic() - started < RUN_LIMIT_SECONDS / 2

    def test_a_server_that_keeps_running_after_input_ends_is_stopped(self, tmp_path: Path) -> None:
        pid_file = tmp_path / "server.pid"
        run = _discover(tmp_path, "--ignore-eof", "--pid-file", str(pid_file))
        assert run.returncode == 0
        assert not _is_running(int(pid_file.read_text()))

    def test_a_command_that_does_not_exist_exits_two(self, tmp_path: Path) -> None:
        run = subprocess.run(
            [str(CONSOLE_SCRIPT), "discover", "--mcp", "--", str(tmp_path / "no-such-server")],
            capture_output=True,
            text=True,
            timeout=RUN_LIMIT_SECONDS,
            check=False,
        )
        assert run.returncode == 2
        assert "cannot start" in run.stderr

    def test_no_shell_reads_the_command(self, tmp_path: Path) -> None:
        marker = tmp_path / "marker"
        run = subprocess.run(
            [str(CONSOLE_SCRIPT), "discover", "--mcp", "--", f"touch {marker}"],
            capture_output=True,
            text=True,
            timeout=RUN_LIMIT_SECONDS,
            check=False,
        )
        assert run.returncode == 2
        assert not marker.exists()


def _is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True
