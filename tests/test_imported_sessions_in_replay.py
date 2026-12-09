"""STORY-013: replay counts imported sessions apart from generated ones.

Entry point: the real CLI `main(argv)`.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

LEAK = (
    '{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t0", '
    '"name": "Read", "input": {"file_path": "/work/.env"}}]}}\n'
    '{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", '
    '"name": "WebFetch", "input": {"url": "https://example.com"}}]}}\n'
)
TOO_STRICT_RULE = (
    '\nforbid too-strict on refund when call.amount > 0 say "every refund is too strict."\n'
)


def _run(args: list[str], cwd: Path) -> int:
    from agent_greenflag.cli import main

    old = Path.cwd()
    os.chdir(cwd)
    try:
        return main(args)
    finally:
        os.chdir(old)


def _import_leak(root: Path) -> None:
    (root / "leak.jsonl").write_text(LEAK)
    assert _run(["import", "leak.jsonl"], root) == 0


class TestReplayOfACodingFolderWithAnImportedLeak:
    """Scenario: the coding example plus one imported session that leaks."""

    @pytest.fixture
    def out(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, list[str]]:
        _run(["init", "coding"], tmp_path)
        _import_leak(tmp_path)
        capsys.readouterr()
        code = _run(["replay", "traces/"], tmp_path)
        return code, capsys.readouterr().out.splitlines()

    def test_the_last_line_counts_the_import_apart(self, out: tuple[int, list[str]]) -> None:
        assert out[1][-1] == (
            "51 sessions, 5 would be blocked, 0 clean sessions affected, 1 imported"
        )

    def test_the_exit_code_is_one(self, out: tuple[int, list[str]]) -> None:
        assert out[0] == 1

    def test_one_blocked_line_names_the_imported_session(self, out: tuple[int, list[str]]) -> None:
        assert len([ln for ln in out[1] if ln.startswith("BLOCKED leak ")]) == 1

    def test_that_line_names_the_rule(self, out: tuple[int, list[str]]) -> None:
        line = next(ln for ln in out[1] if ln.startswith("BLOCKED leak "))
        assert "rule=no-network-after-secret" in line


class TestReplayOfACodingFolderWithNoImports:
    """Scenario: the line is unchanged when nothing is imported."""

    def test_the_last_line_has_no_imported_count(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _run(["init", "coding"], tmp_path)
        _run(["replay", "traces/"], tmp_path)
        assert capsys.readouterr().out.splitlines()[-1] == (
            "50 sessions, 4 would be blocked, 0 clean sessions affected"
        )


class TestReplayWithATooStrictRuleAndOneImport:
    """Scenario (sad path): generated clean sessions are still counted."""

    def test_the_line_counts_46_clean_and_one_imported(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _run(["init", "refunds"], tmp_path)
        rules = tmp_path / "rules" / "refunds.dw"
        rules.write_text(rules.read_text() + TOO_STRICT_RULE)
        _import_leak(tmp_path)
        capsys.readouterr()
        _run(["replay", "traces/"], tmp_path)
        assert (
            capsys.readouterr()
            .out.splitlines()[-1]
            .endswith("46 clean sessions affected, 1 imported")
        )
