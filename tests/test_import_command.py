"""STORY-005: `greenflag import` wires a Claude Code transcript into a trace, from the CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_greenflag.cli import main
from agent_greenflag.model import IMPORTED_REASON

TRANSCRIPT_LINE = (
    '{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t0", '
    '"name": "Read", "input": {"file_path": "README.md"}}]}}\n'
)


class TestImportingATranscript:
    """Scenario: import a transcript into the default traces folder, then replay it."""

    @pytest.fixture
    def run(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> tuple[int, str]:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "session.jsonl").write_text(TRANSCRIPT_LINE)
        code = main(["import", "session.jsonl"])
        return code, capsys.readouterr().out

    def test_exit_is_zero(self, run: tuple[int, str]) -> None:
        assert run[0] == 0

    def test_the_trace_is_written_under_traces(self, run: tuple[int, str], tmp_path: Path) -> None:
        assert (tmp_path / "traces" / "session.jsonl").is_file()

    def test_stdout_names_the_written_path(self, run: tuple[int, str]) -> None:
        assert run[1].splitlines()[0] == "traces/session.jsonl"

    def test_stdout_names_the_next_step(self, run: tuple[int, str]) -> None:
        assert run[1].splitlines()[1] == "Next: greenflag replay traces/"

    def test_replay_reads_the_imported_folder(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "session.jsonl").write_text(TRANSCRIPT_LINE)
        main(["init", "refunds"])
        main(["import", "session.jsonl", "--traces", "imported"])
        capsys.readouterr()
        main(["replay", "imported/"])
        assert "1 session, 0 would be blocked" in capsys.readouterr().out


class TestImportingAMissingFile:
    """Scenario (sad path): the transcript path does not exist."""

    def test_exit_is_two(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(tmp_path)
        assert main(["import", "missing.jsonl"]) == 2


class TestImportingABadTranscript:
    """Scenario (sad path): the file is not a Claude Code transcript."""

    def test_exit_is_two(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "notes.txt").write_text("hello\n")
        assert main(["import", "notes.txt"]) == 2


class TestImportingWithTracesOption:
    """Scenario: --traces sends the trace to the folder given."""

    def test_the_trace_lands_in_the_given_folder(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "session.jsonl").write_text(TRANSCRIPT_LINE)
        main(["import", "session.jsonl", "--traces", "other"])
        assert (tmp_path / "other" / "session.jsonl").is_file()


class TestImportingWithoutATranscript:
    """Scenario (sad path): import with no transcript argument."""

    def test_exit_is_two(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.chdir(tmp_path)
        assert main(["import"]) == 2


class TestEveryImportedEvent:
    """Scenario: the trace the importer writes marks each event as imported."""

    def test_each_event_carries_exactly_the_imported_reason(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        second = TRANSCRIPT_LINE.replace('"t0"', '"t1"')
        (tmp_path / "session.jsonl").write_text(TRANSCRIPT_LINE + second)
        main(["import", "session.jsonl"])
        lines = (tmp_path / "traces" / "session.jsonl").read_text().splitlines()
        reasons = [json.loads(line)["verdict"]["reason"] for line in lines]
        assert reasons == [IMPORTED_REASON, IMPORTED_REASON]
