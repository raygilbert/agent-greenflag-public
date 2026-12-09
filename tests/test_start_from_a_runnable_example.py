"""STORY-006, STORY-007, STORY-010: init and help. Pending until T11 (help: T14)."""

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


class TestInitRefunds:
    """Scenario: init in an empty directory."""

    @pytest.fixture(scope="class")
    @classmethod
    def root(cls, tmp_path_factory: pytest.TempPathFactory) -> Path:
        d = tmp_path_factory.mktemp("init")
        _run(["init", "refunds"], d)
        return d

    def test_the_rules_file_exists(self, root: Path) -> None:
        assert (root / "rules" / "refunds.dw").is_file()

    def test_the_properties_file_exists(self, root: Path) -> None:
        assert (root / "properties.yaml").is_file()

    def test_the_tools_file_exists(self, root: Path) -> None:
        assert (root / "tools.yaml").is_file()

    def test_fifty_traces_exist(self, root: Path) -> None:
        assert len(list((root / "traces").glob("*.jsonl"))) == 50


class TestInitSadPaths:
    """Scenario (sad path): unknown example, existing file."""

    def test_unknown_example_exits_two(self, tmp_path: Path) -> None:
        assert _run(["init", "nonsense"], tmp_path) == 2

    def test_unknown_example_lists_the_choices(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _run(["init", "nonsense"], tmp_path)
        err = capsys.readouterr().err
        assert "refunds" in err
        assert "coding" in err

    def test_existing_file_exits_two(self, tmp_path: Path) -> None:
        (tmp_path / "rules").mkdir()
        (tmp_path / "rules" / "refunds.dw").write_text("mine")
        assert _run(["init", "refunds"], tmp_path) == 2

    def test_existing_file_is_unchanged(self, tmp_path: Path) -> None:
        (tmp_path / "rules").mkdir()
        (tmp_path / "rules" / "refunds.dw").write_text("mine")
        _run(["init", "refunds"], tmp_path)
        assert (tmp_path / "rules" / "refunds.dw").read_text() == "mine"


@pytest.mark.parametrize(
    "command", ["init", "serve", "hook", "replay", "check", "diff", "learn", "review", "mark"]
)
class TestHelpShowsAnExample:
    """Scenario: --help on each command."""

    def test_help_has_an_example_line(
        self, command: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from agent_greenflag.cli import main

        with pytest.raises(SystemExit) as exc:
            main([command, "--help"])
        captured = capsys.readouterr()
        # hook help goes to stderr and exits 2, so a mistyped hook command never allows a call.
        is_hook = command == "hook"
        out = captured.err if is_hook else captured.out
        assert exc.value.code == (2 if is_hook else 0)
        assert any(ln.strip().startswith("Example:") for ln in out.splitlines())
