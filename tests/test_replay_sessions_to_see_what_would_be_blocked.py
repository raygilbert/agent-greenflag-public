"""STORY-003 and STORY-011: replay sessions, summary line.

Pending until T9 (replay) and T11 (init with examples); the summary specs wait for T15.
Entry point: the real CLI `main(argv)`.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest


def _run(args: list[str], cwd: Path) -> int:
    from agent_greenflag.cli import main

    old = Path.cwd()
    os.chdir(cwd)
    try:
        return main(args)
    finally:
        os.chdir(old)


TOO_STRICT_RULE = (
    '\nforbid too-strict on refund when call.amount > 0 say "every refund is too strict."\n'
)


class TestReplayOfTheRefundsExample:
    """Scenario: 50 sessions, 4 with a planted violation."""

    def test_exactly_four_sessions_are_listed(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert _run(["init", "refunds"], tmp_path) == 0
        _run(["replay", "traces/"], tmp_path)
        listed = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("BLOCKED ")]
        assert len(listed) == 4

    def test_the_exit_code_is_one(self, tmp_path: Path) -> None:
        _run(["init", "refunds"], tmp_path)
        assert _run(["replay", "traces/"], tmp_path) == 1


class TestReplayOfAMissingFolder:
    """Scenario (sad path): the folder does not exist."""

    def test_the_exit_code_is_two(self, tmp_path: Path) -> None:
        assert _run(["replay", "nope/"], tmp_path) == 2

    def test_the_message_names_the_path(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _run(["replay", "nope/"], tmp_path)
        assert "nope/" in capsys.readouterr().err


class TestReplayOfAMalformedTraceLine:
    """Scenario (sad path): line 2 is not JSON."""

    @pytest.fixture
    def folder(self, tmp_path: Path) -> Path:
        d = tmp_path / "traces"
        d.mkdir()
        valid_line = (
            '{"schema_version": 1, "session": "s1", "seq": 0, "ts": "2026-12-03T09:00:00Z", '
            '"tool": "refund", "args": {"order": "1042"}, "result": {"ok": true}, '
            '"verdict": {"allowed": true, "reason": "ok"}, "rule_ids": []}'
        )
        (d / "s1.jsonl").write_text(valid_line + "\nnot json\n")
        return tmp_path

    def test_the_exit_code_is_two(self, folder: Path) -> None:
        assert _run(["replay", "traces/"], folder) == 2

    def test_the_message_names_file_and_line(
        self, folder: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _run(["replay", "traces/"], folder)
        assert "s1.jsonl:2" in capsys.readouterr().err


class TestReplaySummaryLine:
    """Scenario: summary on the refunds example."""

    def test_the_last_line_is_the_summary(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _run(["init", "refunds"], tmp_path)
        capsys.readouterr()
        _run(["replay", "traces/"], tmp_path)
        last = capsys.readouterr().out.strip().splitlines()[-1]
        assert last == "50 sessions, 4 would be blocked, 0 clean sessions affected"


class TestReplayWhenACleanSessionIsDenied:
    """Scenario (sad path): a rule change denies a clean session."""

    def test_the_summary_counts_the_clean_session(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _run(["init", "refunds"], tmp_path)
        rules = tmp_path / "rules" / "refunds.dw"
        rules.write_text(rules.read_text() + TOO_STRICT_RULE)
        capsys.readouterr()
        _run(["replay", "traces/"], tmp_path)
        assert "clean sessions affected" in capsys.readouterr().out.strip().splitlines()[-1]

    def test_the_exit_code_is_one(self, tmp_path: Path) -> None:
        _run(["init", "refunds"], tmp_path)
        rules = tmp_path / "rules" / "refunds.dw"
        rules.write_text(rules.read_text() + TOO_STRICT_RULE)
        assert _run(["replay", "traces/"], tmp_path) == 1
