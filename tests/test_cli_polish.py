"""CLI polish: unknown commands get a hint, and `init` with no example shows its usage."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_greenflag.cli import main


class TestUnknownCommandWithAMatch:
    """Scenario: a typo of a real command names the closest command."""

    def test_the_first_line_suggests_the_closest_command(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert main(["relpay"]) == 2
        first = capsys.readouterr().err.splitlines()[0]
        assert first == "agent-greenflag: unknown command 'relpay'. Did you mean 'replay'?"


class TestUnknownCommandWithoutAMatch:
    """Scenario: a word close to no command gets no suggestion."""

    def test_the_first_line_has_no_suggestion(self, capsys: pytest.CaptureFixture[str]) -> None:
        main(["frobnicate"])
        first = capsys.readouterr().err.splitlines()[0]
        assert first == "agent-greenflag: unknown command 'frobnicate'."


class TestInitWithNoExample:
    """Scenario: `greenflag init` alone lists the example names it accepts."""

    def test_the_usage_lists_the_examples(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert main(["init"]) == 2
        assert (
            capsys.readouterr().err == "usage: greenflag init <refunds|coding|oncall> [--seed N]\n"
        )


class TestInitSeed:
    """Scenario: `init oncall --seed N` picks the data set; other examples refuse a seed."""

    def test_a_seed_for_refunds_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        assert main(["init", "refunds", "--seed", "2"]) == 2

    def test_a_seed_for_refunds_writes_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        main(["init", "refunds", "--seed", "2"])
        assert list(tmp_path.iterdir()) == []

    def test_a_non_numeric_seed_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        assert main(["init", "oncall", "--seed", "x"]) == 2

    def test_seed_two_writes_other_traces_than_seed_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        one, two = tmp_path / "one", tmp_path / "two"
        for folder, seed in ((one, "1"), (two, "2")):
            folder.mkdir()
            monkeypatch.chdir(folder)
            main(["init", "oncall", "--seed", seed])
        assert (one / "traces/oncall-07.jsonl").read_text() != (
            two / "traces/oncall-07.jsonl"
        ).read_text()
