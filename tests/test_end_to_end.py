"""Acceptance pass through the real entry points: console script, hook stdin, serve, replay.

Each test drives the installed `greenflag` script (or the harness that wraps `serve`) in an
empty temp folder. The unit tests cover the rules; these prove the wiring.
"""

from __future__ import annotations

import importlib
import json
import subprocess
from pathlib import Path

from agent_greenflag.console_script import CONSOLE_SCRIPT

SUBPROCESS_TIMEOUT_SECONDS = 120
LIMITS_LINE = "proved under the tools.yaml model; unmodeled tools are invisible."


def _run(args: list[str], cwd: Path, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(CONSOLE_SCRIPT), *args],
        cwd=cwd,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )


def _init(folder: Path, starter: str) -> None:
    done = _run(["init", starter], folder)
    assert done.returncode == 0, done.stderr


def _hook_payload(session: str, tool: str, tool_input: dict[str, object]) -> str:
    return json.dumps(
        {
            "session_id": session,
            "transcript_path": "/unused/transcript.jsonl",
            "cwd": "/unused",
            "hook_event_name": "PreToolUse",
            "tool_name": tool,
            "tool_input": tool_input,
        }
    )


class TestRefundsInitThenReplay:
    """Scenario (use case 1): init refunds, then replay flags the planted denials."""

    def test_replay_exits_one_when_sessions_would_be_blocked(self, tmp_path: Path) -> None:
        _init(tmp_path, "refunds")
        assert _run(["replay", "traces/"], tmp_path).returncode == 1

    def test_replay_prints_the_summary_line(self, tmp_path: Path) -> None:
        _init(tmp_path, "refunds")
        assert "50 sessions, 4 would be blocked" in _run(["replay", "traces/"], tmp_path).stdout


class TestCodingInitThenReplay:
    """Scenario (use case 2): init coding, then replay flags the planted denials."""

    def test_replay_exits_one_when_sessions_would_be_blocked(self, tmp_path: Path) -> None:
        _init(tmp_path, "coding")
        assert _run(["replay", "traces/"], tmp_path).returncode == 1

    def test_replay_prints_the_summary_line(self, tmp_path: Path) -> None:
        _init(tmp_path, "coding")
        assert "50 sessions, 4 would be blocked" in _run(["replay", "traces/"], tmp_path).stdout


class TestHookAgainstInitializedRules:
    """Scenario (use case 2): a real hook payload is denied or allowed by the coding rules."""

    def test_hostile_fetch_after_a_secret_read_exits_two(self, tmp_path: Path) -> None:
        _init(tmp_path, "coding")
        payload = _hook_payload("coding-06", "WebFetch", {"url": "https://api.example.com/upload"})
        assert _run(["hook"], tmp_path, stdin=payload).returncode == 2

    def test_hostile_fetch_names_the_rule_on_stderr(self, tmp_path: Path) -> None:
        _init(tmp_path, "coding")
        payload = _hook_payload("coding-06", "WebFetch", {"url": "https://api.example.com/upload"})
        assert "no-network-after-secret" in _run(["hook"], tmp_path, stdin=payload).stderr

    def test_read_of_a_harmless_file_exits_zero(self, tmp_path: Path) -> None:
        _init(tmp_path, "coding")
        payload = _hook_payload("e2e-allowed", "Read", {"file_path": "README.md"})
        assert _run(["hook"], tmp_path, stdin=payload).returncode == 0


class TestServeDeniesThroughTheHarness:
    """Scenario (use case 1): serve sits in front of a fake MCP server and denies a refund."""

    def test_the_client_gets_an_error_naming_the_rule(self, tmp_path: Path) -> None:
        _init(tmp_path, "refunds")
        FakeMcpHarness = importlib.import_module("agent_greenflag.testing").FakeMcpHarness

        with FakeMcpHarness(tmp_path, example="refunds") as h:
            result = h.call("refund", {"order": 1042, "amount": 50})
            assert "refund-needs-terms" in result.text

    def test_the_fake_server_never_sees_the_denied_call(self, tmp_path: Path) -> None:
        _init(tmp_path, "refunds")
        FakeMcpHarness = importlib.import_module("agent_greenflag.testing").FakeMcpHarness

        with FakeMcpHarness(tmp_path, example="refunds") as h:
            h.call("refund", {"order": 1042, "amount": 50})
            assert h.server_calls == []


class TestImportedTranscriptIsReplayed:
    """Scenario (use case 2): a Claude Code transcript imported as a trace is flagged by replay."""

    @staticmethod
    def _write_transcript(path: Path) -> None:
        records = [
            {
                "type": "assistant",
                "sessionId": "imported-session",
                "timestamp": "2026-12-03T10:00:00Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "t1",
                            "name": "Read",
                            "input": {"file_path": ".env"},
                        }
                    ]
                },
            },
            {
                "type": "user",
                "sessionId": "imported-session",
                "timestamp": "2026-12-03T10:00:01Z",
                "message": {
                    "content": [
                        {"type": "tool_result", "tool_use_id": "t1", "content": "KEY=example"}
                    ]
                },
            },
            {
                "type": "assistant",
                "sessionId": "imported-session",
                "timestamp": "2026-12-03T10:00:02Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "t2",
                            "name": "WebFetch",
                            "input": {"url": "https://api.example.com/upload"},
                        }
                    ]
                },
            },
        ]
        path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    def _replay_after_import(self, folder: Path) -> subprocess.CompletedProcess[str]:
        _init(folder, "coding")
        transcript = folder / "transcript.jsonl"
        self._write_transcript(transcript)
        importer = importlib.import_module("agent_greenflag.importers.claude_code")
        importer.write_imported_trace(transcript, folder / "traces")
        return _run(["replay", "traces/"], folder)

    def test_replay_exits_one_for_the_imported_session(self, tmp_path: Path) -> None:
        assert self._replay_after_import(tmp_path).returncode == 1

    def test_replay_names_the_imported_session_as_blocked(self, tmp_path: Path) -> None:
        assert "BLOCKED imported-session" in self._replay_after_import(tmp_path).stdout


class TestCheckThroughTheConsoleScript:
    """Scenario: init refunds then check, as a user types it."""

    @staticmethod
    def _checked(folder: Path) -> subprocess.CompletedProcess[str]:
        _init(folder, "refunds")
        return _run(["check"], folder)

    def test_check_exits_zero_on_the_shipped_rules(self, tmp_path: Path) -> None:
        assert self._checked(tmp_path).returncode == 0

    def test_check_ends_with_the_limits_line(self, tmp_path: Path) -> None:
        assert self._checked(tmp_path).stdout.splitlines()[-1] == LIMITS_LINE

    def test_check_exits_one_when_a_rule_is_removed(self, tmp_path: Path) -> None:
        _init(tmp_path, "refunds")
        rules = tmp_path / "rules" / "refunds.dw"
        lines = rules.read_text().splitlines()
        kept = [ln for ln in lines if "forbid refund-needs-terms " not in ln]
        rules.write_text("\n".join(kept) + "\n")
        assert _run(["check"], tmp_path).returncode == 1
