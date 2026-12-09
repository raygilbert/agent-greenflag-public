"""STORY-021: each proposal opens with one plain-English sentence.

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


class TestTheSentenceAboveTheRule:
    """Scenario: the health check proposal as printed."""

    @pytest.fixture(scope="class")
    @classmethod
    def folder(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
        return _learned(tmp_path_factory)

    def _line_before_the_rule(self, folder: tuple[Path, Run]) -> str:
        lines = folder[1].lines
        index = next(i for i, ln in enumerate(lines) if all_in(ln, HEALTH[:1]) and "forbid" in ln)
        return lines[index - 1]

    def test_the_sentence_names_the_tool_it_guards(self, folder: tuple[Path, Run]) -> None:
        assert "rollback" in self._line_before_the_rule(folder)

    def test_the_sentence_names_the_tool_it_requires(self, folder: tuple[Path, Run]) -> None:
        assert "health_check" in self._line_before_the_rule(folder)

    def test_the_sentence_is_not_grammar(self, folder: tuple[Path, Run]) -> None:
        assert not self._line_before_the_rule(folder).lstrip().startswith("forbid")

    def test_the_sentence_is_saved_with_the_proposal(self, folder: tuple[Path, Run]) -> None:
        saved = json.loads(
            (folder[0] / "proposals" / f"{_id_of(folder[0], HEALTH)}.json").read_text()
        )
        assert saved["sentence"] != ""


class TestNoControlCharactersInTheOutput:
    """Scenario (sad path): the sentence is built from validated names only."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        return _learned(tmp_path_factory)[1]

    def test_stdout_has_no_escape_character(self, run: Run) -> None:
        assert "\x1b" not in run.out
