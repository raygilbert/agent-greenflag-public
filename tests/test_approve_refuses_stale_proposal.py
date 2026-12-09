"""STORY-024: approve refuses a proposal that no longer verifies.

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


class TestStaleApproval:
    """Scenario (sad path): the rule became enforced after learn ran."""

    @pytest.fixture(scope="class")
    @classmethod
    def folder(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
        root, _ = _learned(tmp_path_factory)
        pid = _id_of(root, HEALTH)
        rule = (
            "forbid rollback-needs-health on rollback when "
            "unseen health_check where arg.service == call.service "
            'say "check health of {call.service} first."'
        )
        with (root / "rules" / "oncall.dw").open("a") as handle:
            handle.write(rule + "\n")
        return root, _run(root, "review", "approve", pid)

    def test_the_exit_code_is_two(self, folder: tuple[Path, Run]) -> None:
        assert folder[1].code == 2

    def test_stderr_says_to_re_run_learn(self, folder: tuple[Path, Run]) -> None:
        assert folder[1].err.splitlines() == [
            "rules changed since this proposal, re-run greenflag learn traces/"
        ]

    def test_no_decision_is_recorded(self, folder: tuple[Path, Run]) -> None:
        assert _decisions(folder[0]) == []

    def test_no_learned_rule_is_written(self, folder: tuple[Path, Run]) -> None:
        assert not (folder[0] / "rules" / "learned.dw").exists()
