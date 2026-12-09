"""STORY-019: init oncall writes a runnable use case 4 example. Pending until T38.

Entry point: the installed `greenflag` console script.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest

from agent_greenflag.console_script import CONSOLE_SCRIPT

SUBPROCESS_TIMEOUT_SECONDS = 120
HEALTH = ("on rollback", "unseen health_check where arg.service == call.service")
TICKET = ("on scale_down", "unseen ticket_lookup where arg.service == call.service")
RESTART = ("on restart", "count restart where arg.service == call.service >= 3")


class Run(NamedTuple):
    code: int
    out: str
    err: str

    @property
    def lines(self) -> list[str]:
        return self.out.splitlines()


def _run(root: Path, *args: str) -> Run:
    done = subprocess.run(
        [str(CONSOLE_SCRIPT), *args],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )
    return Run(done.returncode, done.stdout, done.stderr)


def _oncall(factory: pytest.TempPathFactory) -> Path:
    root = factory.mktemp("oncall")
    _run(root, "init", "oncall")
    return root


def _learned(factory: pytest.TempPathFactory) -> tuple[Path, Run]:
    root = _oncall(factory)
    return root, _run(root, "learn", "traces/")


def _ids(root: Path) -> list[str]:
    return sorted(p.stem for p in (root / "proposals").glob("*.json"))


def _id_of(root: Path, needles: tuple[str, ...]) -> str:
    """The id of the one proposal whose text holds every needle."""
    found = [
        p.stem
        for p in sorted((root / "proposals").glob("*.json"))
        if all_in(p.read_text(), needles)
    ]
    return found[0] if len(found) == 1 else f"expected one proposal for {needles}, got {found}"


def all_in(text: str, needles: tuple[str, ...]) -> bool:
    return not [n for n in needles if n not in text]


def _decisions(root: Path) -> list[dict[str, str]]:
    path = root / "proposals" / "decisions.jsonl"
    return [json.loads(ln) for ln in path.read_text().splitlines()] if path.exists() else []


class TestInitOncall:
    """Scenario: init oncall in an empty directory."""

    @pytest.fixture(scope="class")
    @classmethod
    def folder(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
        root = tmp_path_factory.mktemp("init-oncall")
        return root, _run(root, "init", "oncall")

    def test_the_exit_code_is_zero(self, folder: tuple[Path, Run]) -> None:
        assert folder[1].code == 0

    def test_the_rules_file_exists(self, folder: tuple[Path, Run]) -> None:
        assert (folder[0] / "rules" / "oncall.dw").is_file()

    def test_the_properties_file_exists(self, folder: tuple[Path, Run]) -> None:
        assert (folder[0] / "properties.yaml").is_file()

    def test_the_tools_file_exists(self, folder: tuple[Path, Run]) -> None:
        assert (folder[0] / "tools.yaml").is_file()

    def test_fifty_sessions_are_traced(self, folder: tuple[Path, Run]) -> None:
        assert len(list((folder[0] / "traces").glob("*.jsonl"))) == 50

    def test_the_intervention_labels_sit_at_the_folder_root(self, folder: tuple[Path, Run]) -> None:
        assert (folder[0] / "interventions.jsonl").is_file()

    def test_no_intervention_file_hides_under_traces(self, folder: tuple[Path, Run]) -> None:
        assert not (folder[0] / "traces" / "interventions.jsonl").exists()

    def test_the_next_step_is_named(self, folder: tuple[Path, Run]) -> None:
        assert "  greenflag learn traces/" in folder[1].lines


class TestTheShippedExampleChecks:
    """Scenario: check on the fresh oncall folder."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        return _run(_oncall(tmp_path_factory), "check")

    def test_the_exit_code_is_zero(self, run: Run) -> None:
        assert run.code == 0


class TestInitOverAnExistingExample:
    """Scenario (sad path): the folder already holds rules/oncall.dw."""

    @pytest.fixture(scope="class")
    @classmethod
    def folder(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
        root = tmp_path_factory.mktemp("init-twice")
        (root / "rules").mkdir()
        (root / "rules" / "oncall.dw").write_text("# mine\n")
        return root, _run(root, "init", "oncall")

    def test_the_exit_code_is_two(self, folder: tuple[Path, Run]) -> None:
        assert folder[1].code == 2

    def test_the_existing_rules_file_is_unchanged(self, folder: tuple[Path, Run]) -> None:
        assert (folder[0] / "rules" / "oncall.dw").read_text() == "# mine\n"
