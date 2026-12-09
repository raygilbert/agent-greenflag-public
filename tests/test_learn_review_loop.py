"""STORY-025: the use case 4 loop closes.

Entry point: the installed `greenflag` console script.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest

from agent_greenflag.console_script import CONSOLE_SCRIPT
from agent_greenflag.learn.interventions import incident_sessions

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


def _approved_three(factory: pytest.TempPathFactory) -> Path:
    root, _ = _learned(factory)
    for needles in (HEALTH, TICKET, RESTART):
        _run(root, "review", "approve", _id_of(root, needles), "--by", "ana")
    return root


class TestAfterApprovingTheThree:
    """Scenario: the three planted rules are approved."""

    @pytest.fixture(scope="class")
    @classmethod
    def root(cls, tmp_path_factory: pytest.TempPathFactory) -> Path:
        return _approved_three(tmp_path_factory)

    def test_check_exits_zero(self, root: Path) -> None:
        assert _run(root, "check").code == 0

    def test_replay_exits_one_because_incident_sessions_are_blocked(self, root: Path) -> None:
        assert _run(root, "replay", "traces/").code == 1

    def test_replay_affects_no_clean_session(self, root: Path) -> None:
        assert _run(root, "replay", "traces/").lines[-1].endswith("0 clean sessions affected")

    def test_a_second_learn_says_the_marks_then_no_new_proposals(self, root: Path) -> None:
        count = len(incident_sessions(root))
        marked = (
            f"{count} sessions marked as incidents in interventions.jsonl are not used as "
            "clean evidence"
        )
        assert _run(root, "learn", "traces/").lines == [marked, "No new proposals."]


class TestARejectionSurvivesRelearn:
    """Scenario (sad path): the restart budget is rejected, then learn runs again."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        root, _ = _learned(tmp_path_factory)
        _run(root, "review", "reject", _id_of(root, RESTART), "--by", "ana")
        return _run(root, "learn", "traces/")

    def test_the_exit_code_is_zero(self, run: Run) -> None:
        assert run.code == 0

    def test_the_rejected_rule_is_not_proposed_again(self, run: Run) -> None:
        assert RESTART[1] not in run.out


class TestANamedRuleDeniesByItsName:
    """Scenario: approve with --name, then the hook denies a rollback naming the custom id."""

    @pytest.fixture(scope="class")
    @classmethod
    def denial(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        root, _ = _learned(tmp_path_factory)
        _run(
            root, "review", "approve", _id_of(root, HEALTH), "--by", "ana", "--name", "health-first"
        )
        payload = {"session_id": "s1", "tool_name": "rollback", "tool_input": {"service": "api"}}
        done = subprocess.run(
            [str(CONSOLE_SCRIPT), "hook"],
            cwd=root,
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_TIMEOUT_SECONDS,
            check=False,
        )
        return Run(done.returncode, done.stdout, done.stderr)

    def test_the_hook_denies(self, denial: Run) -> None:
        assert denial.code == 2

    def test_the_denial_names_the_custom_id(self, denial: Run) -> None:
        assert "Denied by health-first:" in denial.out + denial.err
