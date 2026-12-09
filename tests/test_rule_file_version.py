"""STORY-012: a rule file can declare its version, and an unsupported version is refused.

Entry point: the real CLI `main(argv)`.
"""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

import pytest

SUMMARY = "50 sessions, 4 would be blocked, 0 clean sessions affected"


def _run(args: list[str], cwd: Path) -> int:
    from agent_greenflag.cli import main

    old = Path.cwd()
    os.chdir(cwd)
    try:
        return main(args)
    finally:
        os.chdir(old)


def _refunds(tmp_path: Path, first_lines: str) -> None:
    assert _run(["init", "refunds"], tmp_path) == 0
    rules = tmp_path / "rules" / "refunds.dw"
    rules.write_text(first_lines + rules.read_text())


class TestReplayWithAVersionOneDeclaration:
    """Scenario: rules/refunds.dw starts with `version 1`."""

    @pytest.fixture(scope="class")
    @classmethod
    def result(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[int, str]:
        root = tmp_path_factory.mktemp("v1")
        _refunds(root, "# refund rules\n\nversion 1\n")
        old, sys.stdout = sys.stdout, io.StringIO()
        try:
            code = _run(["replay", "traces/"], root)
            return code, sys.stdout.getvalue()
        finally:
            sys.stdout = old

    def test_the_exit_code_is_one(self, result: tuple[int, str]) -> None:
        assert result[0] == 1

    def test_the_last_line_is_the_summary(self, result: tuple[int, str]) -> None:
        assert result[1].splitlines()[-1] == SUMMARY


class TestReplayWithNoDeclaration:
    """Scenario: an unchanged example, no declaration, means version 1."""

    def test_the_last_line_is_the_summary(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _run(["init", "refunds"], tmp_path)
        _run(["replay", "traces/"], tmp_path)
        assert capsys.readouterr().out.splitlines()[-1] == SUMMARY


class TestReplayWithAnUnsupportedVersion:
    """Scenario (sad path): rules/refunds.dw starts with `version 2`."""

    @pytest.fixture
    def run(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
        _refunds(tmp_path, "version 2\n")
        code = _run(["replay", "traces/"], tmp_path)
        return code, capsys.readouterr().err

    def test_the_exit_code_is_two(self, run: tuple[int, str]) -> None:
        assert run[0] == 2

    def test_the_message_names_the_version(self, run: tuple[int, str]) -> None:
        assert "unsupported rule file version 2" in run[1]

    def test_the_message_names_the_file_and_line(self, run: tuple[int, str]) -> None:
        assert "refunds.dw:1" in run[1]


class TestReplayWithADeclarationAfterARule:
    """Scenario (sad path): `version 1` comes after the first rule."""

    def test_the_exit_code_is_two(self, tmp_path: Path) -> None:
        _run(["init", "refunds"], tmp_path)
        rules = tmp_path / "rules" / "refunds.dw"
        rules.write_text(rules.read_text() + "\nversion 1\n")
        assert _run(["replay", "traces/"], tmp_path) == 2


class TestHookWithAnUnsupportedVersion:
    """Scenario (sad path): the hook must deny when the rules cannot be read."""

    def test_the_exit_code_is_two(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _refunds(tmp_path, "version 2\n")
        payload = {
            "session_id": "s1",
            "tool_name": "Read",
            "tool_input": {"file_path": "README.md"},
        }
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        assert _run(["hook"], tmp_path) == 2
