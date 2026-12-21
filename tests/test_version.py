"""`greenflag --version` prints the installed version, so a bug report can name it."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from agent_greenflag.cli import main

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def _project_version() -> str:
    version = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["version"]
    assert isinstance(version, str)
    return version


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_prints_the_version_from_pyproject(flag: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([flag]) == 0
    assert capsys.readouterr().out == f"greenflag {_project_version()}\n"


def test_the_usage_names_the_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])
    assert "greenflag --version" in capsys.readouterr().out
