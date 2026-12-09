"""STORY-036: `greenflag diff OLD NEW --tools tools.yaml --depth N` finds a synthetic example.

Entry point: the installed `greenflag` console script.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import pytest

from agent_greenflag.console_script import CONSOLE_SCRIPT

SUBPROCESS_TIMEOUT_SECONDS = 120
WIRE = "T74 wire diff --tools into the CLI"
OLD_RULE = 'forbid refund-limit on refund when call.amount > 100 say "over the limit"\n'
LOOSER_RULE = 'forbid refund-limit on refund when call.amount > 200 say "over the limit"\n'
TOOLS = "schema_version: 2\ntools:\n  refund:\n    args:\n      amount: integer\n"


class Run(NamedTuple):
    code: int
    out: str
    err: str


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


def _workspace(root: Path, new: str) -> Path:
    """old/ and new/ rule folders, tools.yaml, and an empty traces/ that exercises nothing."""
    for name, text in (("old", OLD_RULE), ("new", new)):
        (root / name).mkdir()
        (root / name / "refunds.dw").write_text(text)
    (root / "tools.yaml").write_text(TOOLS)
    (root / "traces").mkdir()
    return root


class TestALoosenedRuleNoTraceExercises:
    """Scenario: the new rules allow a 150 refund and no trace has one."""

    @pytest.fixture
    def run(self, tmp_path: Path) -> Run:
        root = _workspace(tmp_path, LOOSER_RULE)
        return _run(root, "diff", "old/", "new/", "--tools", "tools.yaml", "--depth", "3")

    @pytest.mark.skip(reason=WIRE)
    def test_the_output_shows_a_synthetic_example(self, run: Run) -> None:
        assert "synthetic example" in run.out

    @pytest.mark.skip(reason=WIRE)
    def test_the_exit_code_is_one(self, run: Run) -> None:
        assert run.code == 1

    @pytest.mark.skip(reason=WIRE)
    def test_the_example_is_confirmed_by_both_rule_sets(self, run: Run) -> None:
        assert "confirmed" in run.out


class TestIdenticalRules:
    """Scenario (sad path): nothing differs within the depth."""

    @pytest.fixture
    def run(self, tmp_path: Path) -> Run:
        root = _workspace(tmp_path, OLD_RULE)
        return _run(root, "diff", "old/", "new/", "--tools", "tools.yaml", "--depth", "3")

    @pytest.mark.skip(reason=WIRE)
    def test_the_exit_code_is_zero(self, run: Run) -> None:
        assert run.code == 0

    @pytest.mark.skip(reason=WIRE)
    def test_the_output_is_bounded_not_a_proof(self, run: Run) -> None:
        assert "within depth 3" in run.out


class TestColdStart:
    """Scenario: diff without --tools never loads the prover."""

    @pytest.mark.skip(reason=WIRE)
    def test_neither_prove_nor_z3_is_imported(self, tmp_path: Path) -> None:
        root = _workspace(tmp_path, LOOSER_RULE)
        probe = (
            "import sys; from agent_greenflag.cli import main; "
            "main(['diff', 'old/', 'new/', '--traces', 'traces/']); "
            "bad = [m for m in sys.modules if m.startswith(('agent_greenflag.prove', 'z3'))]; "
            "print(bad)"
        )
        done = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_TIMEOUT_SECONDS,
            check=False,
        )
        assert done.stdout.strip().endswith("[]")
