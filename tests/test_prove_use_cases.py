"""STORY-014: check proves the shipped properties; weakened rule sets are caught.

Entry point: the real console script (`greenflag check`, `greenflag replay`), run as a
subprocess in a fresh folder made by `greenflag init`.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest

from agent_greenflag.console_script import CONSOLE_SCRIPT

SUBPROCESS_TIMEOUT_SECONDS = 120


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


def _init(factory: pytest.TempPathFactory, example: str) -> Path:
    root = factory.mktemp(example)
    assert _run(root, "init", example).code == 0
    return root


def _drop_rule(root: Path, example: str, rule_id: str) -> None:
    path = root / "rules" / f"{example}.dw"
    kept = [ln for ln in path.read_text().splitlines() if f"forbid {rule_id} " not in ln]
    path.write_text("\n".join(kept) + "\n")


def _restore_shipped_rules(root: Path, example: str) -> None:
    shutil.copy(root / "shipped" / f"{example}.dw", root / "rules" / f"{example}.dw")


def _keep_shipped_copy(root: Path, example: str) -> None:
    (root / "shipped").mkdir()
    shutil.copy(root / "rules" / f"{example}.dw", root / "shipped" / f"{example}.dw")


class TestCheckOnTheRefundsExample:
    """Scenario: refunds example straight from init."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        return _run(_init(tmp_path_factory, "refunds"), "check")

    def test_the_exit_code_is_zero(self, run: Run) -> None:
        assert run.code == 0

    def test_the_terms_property_proves(self, run: Run) -> None:
        prefix = "ok   refund-only-after-accepted-terms: proved to depth 8"
        assert any(ln.startswith(prefix) for ln in run.lines)

    def test_the_cap_property_proves(self, run: Run) -> None:
        assert any(
            ln.startswith("ok   refunds-capped-per-session: proved to depth 8") for ln in run.lines
        )


class TestCheckOnTheCodingExample:
    """Scenario: coding example straight from init."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        return _run(_init(tmp_path_factory, "coding"), "check")

    def test_the_exit_code_is_zero(self, run: Run) -> None:
        assert run.code == 0

    def test_the_secret_property_proves(self, run: Run) -> None:
        assert any(
            ln.startswith("ok   no-network-after-secret: proved to depth 8") for ln in run.lines
        )

    def test_force_push_has_no_property(self, run: Run) -> None:
        assert [ln for ln in run.lines if "no-force-push-to-main" in ln] == []


class TestCheckWithADepthOfThree:
    """Scenario: --depth 3 on the refunds example."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        return _run(_init(tmp_path_factory, "refunds"), "check", "--depth", "3")

    def test_every_proved_line_names_depth_three(self, run: Run) -> None:
        proved = [ln.split(" (")[0] for ln in run.lines if ln.startswith("ok ")]
        assert [ln.rsplit(" ", 1)[-1] for ln in proved] == ["3", "3", "3", "3"]


class TestCheckWhenTheTermsRuleIsDeleted:
    """Sad path: refund-needs-terms removed from rules/refunds.dw."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        root = _init(tmp_path_factory, "refunds")
        _drop_rule(root, "refunds", "refund-needs-terms")
        return _run(root, "check")

    def test_the_exit_code_is_one(self, run: Run) -> None:
        assert run.code == 1

    def test_the_terms_property_fails(self, run: Run) -> None:
        assert any(ln.startswith("FAIL refund-only-after-accepted-terms") for ln in run.lines)

    def test_the_cap_property_still_proves(self, run: Run) -> None:
        assert any(ln.startswith("ok   refunds-capped-per-session") for ln in run.lines)


class TestCheckWhenTheSecretRuleIsDeleted:
    """Sad path: no-network-after-secret removed from rules/coding.dw."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        root = _init(tmp_path_factory, "coding")
        _drop_rule(root, "coding", "no-network-after-secret")
        return _run(root, "check")

    def test_the_exit_code_is_one(self, run: Run) -> None:
        assert run.code == 1

    def test_the_secret_property_fails(self, run: Run) -> None:
        assert any(ln.startswith("FAIL no-network-after-secret") for ln in run.lines)


class World(NamedTuple):
    """One weakened example: the check run, then replays of its counterexamples."""

    root: Path
    check: Run
    weakened_replay: Run
    shipped_replay: Run


def _weaken_check_and_replay(factory: pytest.TempPathFactory, example: str, rule_id: str) -> World:
    root = _init(factory, example)
    _keep_shipped_copy(root, example)
    _drop_rule(root, example, rule_id)
    check = _run(root, "check")
    replay_args = ("replay", "counterexamples/", "--rules", "rules/")
    weakened_replay = _run(root, *replay_args)
    _restore_shipped_rules(root, example)
    return World(root, check, weakened_replay, _run(root, *replay_args))


REPLAY_HINT = "  replay it: greenflag replay counterexamples/ --rules rules/"


class TestTheTermsCounterexampleIsSavedAndReplayable:
    """Sad path: the saved trace passes the weakened rules and is blocked by the shipped ones."""

    @pytest.fixture(scope="class")
    @classmethod
    def world(cls, tmp_path_factory: pytest.TempPathFactory) -> World:
        return _weaken_check_and_replay(tmp_path_factory, "refunds", "refund-needs-terms")

    def test_the_failure_is_confirmed_by_the_engine(self, world: World) -> None:
        fails = [
            ln for ln in world.check.lines if ln.startswith("FAIL refund-only-after-accepted-terms")
        ]
        assert fails == [
            "FAIL refund-only-after-accepted-terms: counterexample in 1 call "
            "(depth 8, tools.yaml model), confirmed by the engine"
        ]

    def test_the_trace_is_saved(self, world: World) -> None:
        saved = world.root / "counterexamples" / "refund-only-after-accepted-terms.jsonl"
        assert saved.is_file()

    def test_the_replay_hint_is_printed(self, world: World) -> None:
        assert REPLAY_HINT in world.check.lines

    def test_the_weakened_rules_let_the_trace_through(self, world: World) -> None:
        assert world.weakened_replay.code == 0

    def test_the_shipped_rules_block_the_trace_with_exit_one(self, world: World) -> None:
        assert world.shipped_replay.code == 1

    def test_the_shipped_rules_name_the_terms_rule(self, world: World) -> None:
        blocked = [ln for ln in world.shipped_replay.lines if ln.startswith("BLOCKED")]
        assert "rule=refund-needs-terms" in blocked[0]


class TestTheSecretCounterexampleIsSavedAndReplayable:
    """Sad path: same for the coding example."""

    @pytest.fixture(scope="class")
    @classmethod
    def world(cls, tmp_path_factory: pytest.TempPathFactory) -> World:
        return _weaken_check_and_replay(tmp_path_factory, "coding", "no-network-after-secret")

    def test_the_failure_is_confirmed_by_the_engine(self, world: World) -> None:
        fails = [ln for ln in world.check.lines if ln.startswith("FAIL")]
        assert fails == [
            "FAIL no-network-after-secret: counterexample in 2 calls "
            "(depth 8, tools.yaml model), confirmed by the engine"
        ]

    def test_the_trace_is_saved(self, world: World) -> None:
        saved = world.root / "counterexamples" / "no-network-after-secret.jsonl"
        assert saved.is_file()

    def test_the_replay_hint_is_printed(self, world: World) -> None:
        assert REPLAY_HINT in world.check.lines

    def test_the_weakened_rules_let_the_trace_through(self, world: World) -> None:
        assert world.weakened_replay.code == 0

    def test_the_shipped_rules_block_the_trace_with_exit_one(self, world: World) -> None:
        assert world.shipped_replay.code == 1

    def test_the_shipped_rules_name_the_secret_rule(self, world: World) -> None:
        blocked = [ln for ln in world.shipped_replay.lines if ln.startswith("BLOCKED")]
        assert "rule=no-network-after-secret" in blocked[0]


class TestCheckWhenTheSessionCapIsLoosened:
    """Sad path: 200 raised to 100000 in the refund-session-cap rule."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        root = _init(tmp_path_factory, "refunds")
        path = root / "rules" / "refunds.dw"
        path.write_text(path.read_text().replace("> 200 ", "> 100000 "))
        return _run(root, "check")

    def test_the_exit_code_is_one(self, run: Run) -> None:
        assert run.code == 1

    def test_the_cap_property_fails(self, run: Run) -> None:
        assert any(ln.startswith("FAIL refunds-capped-per-session") for ln in run.lines)
