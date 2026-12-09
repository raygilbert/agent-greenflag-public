"""STORY-017: check stops with the file and line instead of proving something false.

Entry point: the real CLI `main(argv)`.
"""

from __future__ import annotations

import contextlib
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


class TestAVersionOnePropertiesFile:
    """Scenario: properties.yaml says schema_version 1."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        root = _init(tmp_path_factory, "refunds")
        (root / "properties.yaml").write_text("schema_version: 1\nproperties: []\n")
        return _run(root, "check")

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_the_message_says_version_one_is_no_longer_read(self, run: Run) -> None:
        assert "schema_version 1 is no longer read." in run.err


class TestARuleOnAnUnknownTool:
    """Scenario: rules/refunds.dw has a rule on a tool tools.yaml does not list."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        root = _init(tmp_path_factory, "refunds")
        path = root / "rules" / "refunds.dw"
        path.write_text(path.read_text() + "forbid no-wire on wire_transfer\n")
        return _run(root, "check")

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_the_message_names_the_file_line_and_tool(self, run: Run) -> None:
        assert "rules/refunds.dw:4" in run.err
        assert "wire_transfer" in run.err


class TestAPropertyOnAnUnknownField:
    """Scenario: a property tests result.status, which terms_response does not declare."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        root = _init(tmp_path_factory, "refunds")
        (root / "properties.yaml").write_text(
            "schema_version: 2\n"
            "properties:\n"
            "  - id: bad-field\n"
            "    text: Uses a field that does not exist.\n"
            '    never: refund when unseen terms_response where result.status == "ok"\n'
        )
        return _run(root, "check")

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_the_message_names_the_file_and_field(self, run: Run) -> None:
        assert "properties.yaml" in run.err
        assert "status" in run.err


class TestATimeoutIsNotAProof:
    """Scenario: --timeout 0.001."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        return _run(_init(tmp_path_factory, "refunds"), "check", "--timeout", "0.001")

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_no_line_says_proved(self, run: Run) -> None:
        assert [ln for ln in run.lines if "proved" in ln and ln.startswith("ok ")] == []


class TestADepthOutOfRange:
    """Sad path: --depth 33."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        return _run(_init(tmp_path_factory, "refunds"), "check", "--depth", "33")

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_the_message_gives_the_range(self, run: Run) -> None:
        assert "depth must be 1 to 32" in run.err
