"""STORY-016: counterexamples are saved as traces, confirmed, and replayable.

Entry point: the real CLI `main(argv)`.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
from typing import NamedTuple

import pytest


class Run(NamedTuple):
    code: int
    out: str
    err: str

    @property
    def lines(self) -> list[str]:
        return self.out.splitlines()


def _run(root: Path, *args: str) -> Run:
    from agent_greenflag.cli import main

    old = Path.cwd()
    out, err = io.StringIO(), io.StringIO()
    os.chdir(root)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(args))
    finally:
        os.chdir(old)
    return Run(code, out.getvalue(), err.getvalue())


def _init(factory: pytest.TempPathFactory, example: str) -> Path:
    root = factory.mktemp(example)
    assert _run(root, "init", example).code == 0
    return root


def _drop_rule(root: Path, example: str, rule_id: str) -> None:
    path = root / "rules" / f"{example}.dw"
    kept = [ln for ln in path.read_text().splitlines() if f"forbid {rule_id} " not in ln]
    path.write_text("\n".join(kept) + "\n")


PROP = "refund-only-after-accepted-terms"


def _failing(factory: pytest.TempPathFactory) -> Path:
    root = _init(factory, "refunds")
    _drop_rule(root, "refunds", "refund-needs-terms")
    return root


class TestASavedCounterexample:
    """Scenario: check fails on the refunds example without its terms rule."""

    @pytest.fixture(scope="class")
    @classmethod
    def folder(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
        root = _failing(tmp_path_factory)
        return root, _run(root, "check")

    def test_the_file_exists(self, folder: tuple[Path, Run]) -> None:
        assert (folder[0] / "counterexamples" / f"{PROP}.jsonl").is_file()

    def test_the_session_is_named_after_the_property(self, folder: tuple[Path, Run]) -> None:
        first = (folder[0] / "counterexamples" / f"{PROP}.jsonl").read_text().splitlines()[0]
        assert json.loads(first)["session"] == f"check-{PROP}"

    def test_the_replay_command_is_printed(self, folder: tuple[Path, Run]) -> None:
        assert "replay it: greenflag replay counterexamples/ --rules rules/" in [
            ln.strip() for ln in folder[1].lines
        ]


class TestReplayingAfterTheFix:
    """Scenario: the rule comes back and the saved trace is replayed."""

    @pytest.fixture(scope="class")
    @classmethod
    def replay(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        from agent_greenflag.examples.rules import REFUND_RULES

        root = _failing(tmp_path_factory)
        assert _run(root, "check").code == 1
        (root / "rules" / "refunds.dw").write_text(REFUND_RULES + "\n")
        return _run(root, "replay", "counterexamples/")

    def test_the_exit_code_is_one(self, replay: Run) -> None:
        assert replay.code == 1

    def test_one_blocked_line_names_the_terms_rule(self, replay: Run) -> None:
        blocked = [ln for ln in replay.lines if ln.startswith("BLOCKED")]
        assert [ln for ln in blocked if "rule=refund-needs-terms" in ln] != []


class TestAStaleCounterexample:
    """Scenario: an earlier failing run left a file; the rules are restored."""

    @pytest.fixture(scope="class")
    @classmethod
    def after(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
        from agent_greenflag.examples.rules import REFUND_RULES

        root = _failing(tmp_path_factory)
        assert _run(root, "check").code == 1
        (root / "rules" / "refunds.dw").write_text(REFUND_RULES + "\n")
        return root, _run(root, "check")

    def test_the_run_proves(self, after: tuple[Path, Run]) -> None:
        assert after[1].code == 0

    def test_the_stale_file_is_gone(self, after: tuple[Path, Run]) -> None:
        assert not (after[0] / "counterexamples" / f"{PROP}.jsonl").exists()


class TestOutChoosesTheFolder:
    """Scenario: --out found/."""

    @pytest.fixture(scope="class")
    @classmethod
    def root(cls, tmp_path_factory: pytest.TempPathFactory) -> Path:
        root = _failing(tmp_path_factory)
        assert _run(root, "check", "--out", "found/").code == 1
        return root

    def test_the_file_is_in_the_chosen_folder(self, root: Path) -> None:
        assert (root / "found" / f"{PROP}.jsonl").is_file()

    def test_the_default_folder_is_not_created(self, root: Path) -> None:
        assert not (root / "counterexamples").exists()


class TestASymlinkedOutputFolder:
    """Sad path: counterexamples is a symlink to somewhere else."""

    @pytest.fixture(scope="class")
    @classmethod
    def setup(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, Run]:
        root = _failing(tmp_path_factory)
        elsewhere = tmp_path_factory.mktemp("elsewhere")
        (root / "counterexamples").symlink_to(elsewhere, target_is_directory=True)
        return root, elsewhere, _run(root, "check")

    def test_the_exit_code_is_two(self, setup: tuple[Path, Path, Run]) -> None:
        assert setup[2].code == 2

    def test_nothing_is_written_through_the_link(self, setup: tuple[Path, Path, Run]) -> None:
        assert list(setup[1].iterdir()) == []
