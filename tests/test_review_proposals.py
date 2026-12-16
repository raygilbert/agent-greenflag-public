"""STORY-023: review lists, approves and rejects proposals.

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


def _after_learn(factory: pytest.TempPathFactory) -> Path:
    return _learned(factory)[0]


class TestListingOpenProposals:
    """Scenario: review after learn."""

    @pytest.fixture(scope="class")
    @classmethod
    def folder(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
        root = _after_learn(tmp_path_factory)
        return root, _run(root, "review")

    def test_the_exit_code_is_zero(self, folder: tuple[Path, Run]) -> None:
        assert folder[1].code == 0

    def test_every_open_id_is_listed(self, folder: tuple[Path, Run]) -> None:
        assert sorted(set(re.findall(r"learned-[a-z-]+-[0-9a-f]{8}", folder[1].out))) == _ids(
            folder[0]
        )


class TestApprovingAProposal:
    """Scenario: approve the health check proposal as ana."""

    @pytest.fixture(scope="class")
    @classmethod
    def folder(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
        root = _after_learn(tmp_path_factory)
        return root, _run(root, "review", "approve", _id_of(root, HEALTH), "--by", "ana")

    def test_the_exit_code_is_zero(self, folder: tuple[Path, Run]) -> None:
        assert folder[1].code == 0

    def test_the_learned_file_starts_with_the_version_line(self, folder: tuple[Path, Run]) -> None:
        assert (folder[0] / "rules" / "learned.dw").read_text().splitlines()[0] == "version 1"

    def test_the_learned_file_holds_the_rule(self, folder: tuple[Path, Run]) -> None:
        assert HEALTH[1] in (folder[0] / "rules" / "learned.dw").read_text()

    def test_one_decision_is_recorded(self, folder: tuple[Path, Run]) -> None:
        assert len(_decisions(folder[0])) == 1

    def test_the_decision_says_approved(self, folder: tuple[Path, Run]) -> None:
        assert _decisions(folder[0])[0]["decision"] == "approved"

    def test_the_decision_names_who(self, folder: tuple[Path, Run]) -> None:
        assert _decisions(folder[0])[0]["who"] == "ana"

    def test_the_decision_has_a_utc_time(self, folder: tuple[Path, Run]) -> None:
        assert re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z", _decisions(folder[0])[0]["when"]
        )

    def test_the_approved_id_leaves_the_open_list(self, folder: tuple[Path, Run]) -> None:
        listing = _run(folder[0], "review").out
        assert _id_of(folder[0], HEALTH) not in listing


class TestRejectingAProposal:
    """Scenario: reject the restart budget as ana."""

    @pytest.fixture(scope="class")
    @classmethod
    def folder(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
        root = _after_learn(tmp_path_factory)
        return root, _run(root, "review", "reject", _id_of(root, RESTART), "--by", "ana")

    def test_the_exit_code_is_zero(self, folder: tuple[Path, Run]) -> None:
        assert folder[1].code == 0

    def test_the_decision_says_rejected(self, folder: tuple[Path, Run]) -> None:
        assert _decisions(folder[0])[0]["decision"] == "rejected"

    def test_no_rule_is_written(self, folder: tuple[Path, Run]) -> None:
        assert not (folder[0] / "rules" / "learned.dw").exists()


class TestReviewHelp:
    """Scenario: review --help."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        return _run(tmp_path_factory.mktemp("help"), "review", "--help")

    def test_the_exit_code_is_zero(self, run: Run) -> None:
        assert run.code == 0

    def test_the_help_shows_the_list_example(self, run: Run) -> None:
        assert "  greenflag review" in run.lines

    def test_the_help_shows_the_approve_example(self, run: Run) -> None:
        assert len([ln for ln in run.lines if ln.startswith("  greenflag review approve ")]) == 2


class TestNoProposalsYet:
    """Scenario (sad path): review before learn."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        return _run(_oncall(tmp_path_factory), "review")

    def test_the_exit_code_is_zero(self, run: Run) -> None:
        assert run.code == 0

    def test_the_output_says_what_to_run(self, run: Run) -> None:
        assert run.lines == [
            "No proposals. Run greenflag learn on your traces folder first (default traces/)"
        ]


class TestUnknownId:
    """Scenario (sad path): approve an id that does not exist."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        return _run(_after_learn(tmp_path_factory), "review", "approve", "nope")

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_stderr_is_one_line(self, run: Run) -> None:
        assert len(run.err.splitlines()) == 1

    def test_stderr_names_the_id(self, run: Run) -> None:
        assert "nope" in run.err


class TestApprovingTwice:
    """Scenario (sad path): the same proposal is approved again."""

    @pytest.fixture(scope="class")
    @classmethod
    def folder(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
        root = _after_learn(tmp_path_factory)
        pid = _id_of(root, HEALTH)
        _run(root, "review", "approve", pid, "--by", "ana")
        return root, _run(root, "review", "approve", pid, "--by", "ana")

    def test_the_output_says_already_approved(self, folder: tuple[Path, Run]) -> None:
        assert "already approved" in folder[1].out

    def test_the_decision_is_not_logged_twice(self, folder: tuple[Path, Run]) -> None:
        assert len(_decisions(folder[0])) == 1


class TestControlCharacterInWho:
    """Scenario (sad path): --by carries an escape character."""

    @pytest.fixture(scope="class")
    @classmethod
    def folder(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
        root = _after_learn(tmp_path_factory)
        return root, _run(root, "review", "approve", _id_of(root, HEALTH), "--by", "a\x1bb")

    def test_the_exit_code_is_two(self, folder: tuple[Path, Run]) -> None:
        assert folder[1].code == 2

    def test_no_rule_is_written(self, folder: tuple[Path, Run]) -> None:
        assert not (folder[0] / "rules" / "learned.dw").exists()
