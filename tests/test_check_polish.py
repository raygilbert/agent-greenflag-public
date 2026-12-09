"""T35: a user in an empty or fresh folder gets next steps, and a timeout is visible on stdout."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_greenflag.cli import main
from agent_greenflag.prove import check

LIMITS_LINE = "proved under the tools.yaml model; unmodeled tools are invisible."
HINT = "Run 'greenflag init refunds', 'coding' or 'oncall' here, or pass"


def _init_refunds(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.chdir(root)
    main(["init", "refunds"])


class TestMissingInputs:
    def test_an_empty_folder_names_the_rules_and_the_fix(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.chdir(tmp_path)
        check.run_check([])
        assert capsys.readouterr().err.strip() == (
            f"greenflag check: rules not found. {HINT} --rules PATH."
        )

    def test_an_empty_folder_exits_two(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        assert check.run_check([]) == 2

    def test_a_missing_properties_file_names_the_flag(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _init_refunds(monkeypatch, tmp_path)
        (tmp_path / "properties.yaml").unlink()
        capsys.readouterr()
        check.run_check([])
        assert (
            "properties.yaml not found. Pass --properties PATH, or run 'greenflag init refunds' "
            "in a new folder and copy it from there."
        ) in capsys.readouterr().err

    def test_a_missing_tools_file_names_the_flag(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _init_refunds(monkeypatch, tmp_path)
        (tmp_path / "tools.yaml").unlink()
        capsys.readouterr()
        check.run_check([])
        assert (
            "tools.yaml not found. Pass --tools PATH, or run 'greenflag init refunds' "
            "in a new folder and copy it from there."
        ) in capsys.readouterr().err


class TestATimedOutProperty:
    def test_stdout_gets_a_timeout_line(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _init_refunds(monkeypatch, tmp_path)
        capsys.readouterr()
        check.run_check(["--timeout", "0.000001", "--depth", "3"])
        lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("TIMEOUT ")]
        assert lines[0].endswith(" Raise --timeout or lower --depth.")

    def test_the_last_stdout_line_is_still_the_limits_line(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _init_refunds(monkeypatch, tmp_path)
        capsys.readouterr()
        check.run_check(["--timeout", "0.000001", "--depth", "3"])
        assert capsys.readouterr().out.splitlines()[-1] == LIMITS_LINE

    def test_the_timeout_is_not_repeated_on_stderr(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _init_refunds(monkeypatch, tmp_path)
        capsys.readouterr()
        check.run_check(["--timeout", "0.000001", "--depth", "3"])
        assert ": not proved, timeout" not in capsys.readouterr().err


def test_init_points_at_check_then_replay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    main(["init", "refunds"])
    assert capsys.readouterr().out.splitlines()[-1] == (
        "Next: greenflag check (prove properties.yaml), or greenflag replay traces/"
    )
