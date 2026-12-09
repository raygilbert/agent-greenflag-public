"""STORY-020: learn proposes the three planted rules, also on held-out seed 2.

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


class TestLearnOnSeedOne:
    """Scenario: learn traces/ on the oncall example."""

    @pytest.fixture(scope="class")
    @classmethod
    def folder(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
        return _learned(tmp_path_factory)

    def test_the_exit_code_is_zero(self, folder: tuple[Path, Run]) -> None:
        assert folder[1].code == 0

    def test_rollback_needs_a_health_check_on_the_same_service(
        self, folder: tuple[Path, Run]
    ) -> None:
        assert _id_of(folder[0], HEALTH).startswith("learned-")

    def test_scale_down_needs_a_ticket_on_the_same_service(self, folder: tuple[Path, Run]) -> None:
        assert _id_of(folder[0], TICKET).startswith("learned-")

    def test_restarts_are_capped_at_three_per_service_per_session(
        self, folder: tuple[Path, Run]
    ) -> None:
        assert _id_of(folder[0], RESTART).startswith("learned-")

    def test_at_most_two_proposals_are_not_planted(self, folder: tuple[Path, Run]) -> None:
        assert len(_ids(folder[0])) <= 5

    def test_every_proposal_states_its_support(self, folder: tuple[Path, Run]) -> None:
        assert len(re.findall(r"held in \d+ of \d+ sessions", folder[1].out)) == len(
            _ids(folder[0])
        )


class TestEvidenceForTheHealthCheckRule:
    """Scenario: the health check proposal block carries evidence and verdicts."""

    @pytest.fixture(scope="class")
    @classmethod
    def block(cls, tmp_path_factory: pytest.TempPathFactory) -> str:
        root, run = _learned(tmp_path_factory)
        pid = _id_of(root, HEALTH)
        start = run.out.index(pid)
        nxt = run.out.find("\nlearned-", start + len(pid))
        return run.out[start : nxt if nxt != -1 else len(run.out)]

    def test_a_blocked_session_is_shown_as_file_and_line(self, block: str) -> None:
        assert re.search(r"traces/[\w.-]+\.jsonl:\d+", block) is not None

    def test_the_replay_result_is_shown(self, block: str) -> None:
        assert "replay" in block.lower()

    def test_every_shipped_property_has_a_verdict_line(self, block: str) -> None:
        assert len(re.findall(r"^\s*(?:proved|PROVED)\b", block, re.MULTILINE)) == 3


@pytest.mark.parametrize("seed", ["1", "2"])
class TestLearnOnEachSeed:
    """Scenario: `init oncall --seed N` then learn. Seed 2 is laid out differently."""

    @pytest.fixture
    def root(self, seed: str, tmp_path: Path) -> Path:
        _run(tmp_path, "init", "oncall", "--seed", seed)
        _run(tmp_path, "learn", "traces/")
        return tmp_path

    def test_the_health_check_rule_is_proposed(self, root: Path) -> None:
        assert _id_of(root, HEALTH).startswith("learned-")

    def test_the_ticket_rule_is_proposed(self, root: Path) -> None:
        assert _id_of(root, TICKET).startswith("learned-")

    def test_the_restart_budget_is_proposed(self, root: Path) -> None:
        assert _id_of(root, RESTART).startswith("learned-")

    def test_nothing_but_the_three_is_proposed(self, root: Path) -> None:
        assert len(_ids(root)) == 3


class TestNothingUnverifiedIsShown:
    """Scenario (sad path): printed ids and saved proposals are the same set."""

    @pytest.fixture(scope="class")
    @classmethod
    def folder(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
        return _learned(tmp_path_factory)

    def test_every_printed_id_has_a_file(self, folder: tuple[Path, Run]) -> None:
        printed = sorted(set(re.findall(r"learned-[a-z-]+-[0-9a-f]{8}", folder[1].out)))
        assert printed == _ids(folder[0])
