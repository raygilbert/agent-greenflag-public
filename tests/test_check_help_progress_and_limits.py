"""STORY-018: check explains itself: help with an example, progress on stderr, a limits line.

Entry point: the real CLI `main(argv)`.
"""

from __future__ import annotations

import contextlib
import importlib
import io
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
            try:
                code = main(list(args))
            except SystemExit as stop:
                # --help prints and exits with SystemExit; its code is the exit code.
                code = stop.code if isinstance(stop.code, int) else 1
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


LIMITS = "proved under the tools.yaml model; unmodeled tools are invisible."


class TestCheckHelp:
    """Scenario: greenflag check --help in an empty folder."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        return _run(tmp_path_factory.mktemp("empty"), "check", "--help")

    def test_the_exit_code_is_zero(self, run: Run) -> None:
        assert run.code == 0

    def test_the_example_line_is_present(self, run: Run) -> None:
        assert "  greenflag check --depth 8" in run.lines


class TestTheLimitsLine:
    """Scenario: a normal check run on the refunds example."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        return _run(_init(tmp_path_factory, "refunds"), "check")

    def test_the_last_line_names_the_limits(self, run: Run) -> None:
        assert run.lines[-1] == LIMITS


class TestProgressOnStderr:
    """Scenario: the progress threshold is set to zero so every step reports."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        check = importlib.import_module("agent_greenflag.prove.check")
        patch = pytest.MonkeyPatch()
        patch.setattr(check, "PROGRESS_AFTER_SECONDS", 0.0)
        try:
            return _run(_init(tmp_path_factory, "refunds"), "check", "--depth", "2")
        finally:
            patch.undo()

    def test_stderr_has_the_first_step(self, run: Run) -> None:
        assert "depth 1 of 2..." in run.err.splitlines()

    def test_stdout_has_no_progress(self, run: Run) -> None:
        assert [ln for ln in run.lines if ln.startswith("depth ")] == []
