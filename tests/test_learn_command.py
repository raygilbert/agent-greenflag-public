"""STORY-022: learn writes only verified proposals and fails clearly.

Entry point: the installed `greenflag` console script.
"""

from __future__ import annotations

import json
import re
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


class TestLearnWritesProposals:
    """Scenario: learn traces/ on the oncall example."""

    @pytest.fixture(scope="class")
    @classmethod
    def folder(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
        return _learned(tmp_path_factory)

    def test_the_exit_code_is_zero(self, folder: tuple[Path, Run]) -> None:
        assert folder[1].code == 0

    def test_each_printed_id_has_one_proposal_file(self, folder: tuple[Path, Run]) -> None:
        printed = sorted(set(re.findall(r"learned-[a-z-]+-[0-9a-f]{8}", folder[1].out)))
        assert printed == _ids(folder[0])


class TestLearnIsDeterministic:
    """Scenario: two fresh copies of the example give the same output."""

    @pytest.fixture(scope="class")
    @classmethod
    def outputs(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[str, str]:
        return _learned(tmp_path_factory)[1].out, _learned(tmp_path_factory)[1].out

    def test_the_two_outputs_are_identical(self, outputs: tuple[str, str]) -> None:
        assert outputs[0] == outputs[1]


class TestAlreadyEnforcedRulesAreSkipped:
    """Scenario: the health check rule is already in rules/oncall.dw."""

    @pytest.fixture(scope="class")
    @classmethod
    def root(cls, tmp_path_factory: pytest.TempPathFactory) -> Path:
        root = _oncall(tmp_path_factory)
        rule = (
            "forbid rollback-needs-health on rollback when "
            "unseen health_check where arg.service == call.service "
            'say "check health of {call.service} first."'
        )
        with (root / "rules" / "oncall.dw").open("a") as handle:
            handle.write(rule + "\n")
        _run(root, "learn", "traces/")
        return root

    def test_no_health_check_proposal_is_written(self, root: Path) -> None:
        assert [
            p for p in _ids(root) if all_in((root / "proposals" / f"{p}.json").read_text(), HEALTH)
        ] == []


class TestLearnHelp:
    """Scenario: learn --help."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        return _run(tmp_path_factory.mktemp("help"), "learn", "--help")

    def test_the_exit_code_is_zero(self, run: Run) -> None:
        assert run.code == 0

    def test_the_help_shows_a_runnable_example(self, run: Run) -> None:
        assert "  greenflag learn traces/" in run.lines


class TestMissingTraces:
    """Scenario (sad path): the traces folder does not exist."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        return _run(_oncall(tmp_path_factory), "learn", "nowhere/")

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_stderr_is_one_line(self, run: Run) -> None:
        assert len(run.err.splitlines()) == 1

    def test_stderr_names_the_folder(self, run: Run) -> None:
        assert "nowhere" in run.err


class TestEmptyTraces:
    """Scenario (sad path): traces/ holds no sessions."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        root = _oncall(tmp_path_factory)
        for old in (root / "traces").glob("*.jsonl"):
            old.unlink()
        return _run(root, "learn", "traces/")

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_stderr_is_one_line(self, run: Run) -> None:
        assert len(run.err.splitlines()) == 1


class TestCorruptTrace:
    """Scenario (sad path): one trace file holds a line that is not JSON."""

    @pytest.fixture(scope="class")
    @classmethod
    def folder(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
        root = _oncall(tmp_path_factory)
        (root / "traces" / "broken.jsonl").write_text("not json\n")
        return root, _run(root, "learn", "traces/")

    def test_the_exit_code_is_two(self, folder: tuple[Path, Run]) -> None:
        assert folder[1].code == 2

    def test_stderr_is_one_line(self, folder: tuple[Path, Run]) -> None:
        assert len(folder[1].err.splitlines()) == 1

    def test_stderr_names_the_file_and_line(self, folder: tuple[Path, Run]) -> None:
        assert "broken.jsonl:1" in folder[1].err

    def test_nothing_is_written(self, folder: tuple[Path, Run]) -> None:
        assert not (folder[0] / "proposals").exists()
