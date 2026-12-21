"""STORY-006 and STORY-007: `greenflag init` refusals, rollback, determinism.

Entry point: the real CLI `main(argv)`, run from a temporary folder (cwd is changed for the call).
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

import agent_greenflag.init as init_module
from agent_greenflag.cli import STARTERS
from agent_greenflag.init import run_init


def _run(args: list[str], cwd: Path) -> int:
    from agent_greenflag.cli import main

    old = Path.cwd()
    os.chdir(cwd)
    try:
        return main(args)
    finally:
        os.chdir(old)


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


class TestInitCoding:
    """Scenario: the second example writes the same three starter files and 50 traces."""

    def test_the_rules_file_is_named_after_the_example(self, tmp_path: Path) -> None:
        _run(["init", "coding"], tmp_path)
        assert (tmp_path / "rules" / "coding.dw").is_file()

    def test_fifty_traces_are_written(self, tmp_path: Path) -> None:
        _run(["init", "coding"], tmp_path)
        assert len(list((tmp_path / "traces").glob("*.jsonl"))) == 50


class TestInitRefusesExistingFiles:
    """Scenario (sad path): init never overwrites or extends what is already there."""

    def test_an_existing_trace_exits_two(self, tmp_path: Path) -> None:
        (tmp_path / "traces").mkdir()
        (tmp_path / "traces" / "refunds-01.jsonl").write_text("mine\n")
        assert _run(["init", "refunds"], tmp_path) == 2

    def test_an_existing_trace_is_kept(self, tmp_path: Path) -> None:
        (tmp_path / "traces").mkdir()
        (tmp_path / "traces" / "refunds-01.jsonl").write_text("mine\n")
        _run(["init", "refunds"], tmp_path)
        assert (tmp_path / "traces" / "refunds-01.jsonl").read_text() == "mine\n"

    def test_an_existing_properties_file_exits_two(self, tmp_path: Path) -> None:
        (tmp_path / "properties.yaml").write_text("mine")
        assert _run(["init", "refunds"], tmp_path) == 2

    def test_the_refusal_names_the_file(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (tmp_path / "properties.yaml").write_text("mine")
        _run(["init", "refunds"], tmp_path)
        assert "refusing to overwrite existing properties.yaml" in capsys.readouterr().err

    def test_a_refusal_writes_nothing_else(self, tmp_path: Path) -> None:
        (tmp_path / "properties.yaml").write_text("mine")
        _run(["init", "refunds"], tmp_path)
        assert sorted(p.name for p in tmp_path.iterdir()) == ["properties.yaml"]


class TestInitRefusesSymlinks:
    """Scenario (sad path): a symbolic link in the way is never followed."""

    def test_a_symlinked_rules_folder_exits_two(self, tmp_path: Path) -> None:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (tmp_path / "work").mkdir()
        (tmp_path / "work" / "rules").symlink_to(elsewhere, target_is_directory=True)
        assert _run(["init", "refunds"], tmp_path / "work") == 2

    def test_a_symlinked_rules_folder_is_not_written_through(self, tmp_path: Path) -> None:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (tmp_path / "work").mkdir()
        (tmp_path / "work" / "rules").symlink_to(elsewhere, target_is_directory=True)
        _run(["init", "refunds"], tmp_path / "work")
        assert list(elsewhere.iterdir()) == []

    def test_a_dangling_symlink_at_a_target_exits_two(self, tmp_path: Path) -> None:
        (tmp_path / "tools.yaml").symlink_to(tmp_path / "nowhere.yaml")
        assert _run(["init", "refunds"], tmp_path) == 2

    def test_a_dangling_symlink_is_not_replaced(self, tmp_path: Path) -> None:
        (tmp_path / "tools.yaml").symlink_to(tmp_path / "nowhere.yaml")
        _run(["init", "refunds"], tmp_path)
        assert (tmp_path / "tools.yaml").is_symlink()


class TestInitRefusesBadArguments:
    """Scenario (sad path): unknown or extra arguments write nothing."""

    def test_an_unknown_example_writes_nothing(self, tmp_path: Path) -> None:
        _run(["init", "../escape"], tmp_path)
        assert list(tmp_path.iterdir()) == []

    def test_an_unknown_example_names_the_argument(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _run(["init", "../escape"], tmp_path)
        assert "unknown example '../escape'" in capsys.readouterr().err

    def test_an_extra_argument_exits_two(self, tmp_path: Path) -> None:
        assert _run(["init", "refunds", "extra"], tmp_path) == 2

    def test_a_missing_argument_exits_two(self, tmp_path: Path) -> None:
        assert _run(["init"], tmp_path) == 2


class TestInitRollback:
    """Scenario (sad path): a write fails after some files exist; nothing is left behind."""

    @pytest.fixture
    def failing_traces(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fail(path: Path, events: object) -> None:
            raise OSError("disk full (simulated)")

        monkeypatch.setattr(init_module, "write_events", fail)

    def test_the_folder_is_left_empty(self, tmp_path: Path, failing_traces: None) -> None:
        _run(["init", "refunds"], tmp_path)
        assert list(tmp_path.iterdir()) == []

    def test_the_exit_code_is_two(self, tmp_path: Path, failing_traces: None) -> None:
        assert _run(["init", "refunds"], tmp_path) == 2

    def test_the_message_names_the_write_error(
        self, tmp_path: Path, failing_traces: None, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _run(["init", "refunds"], tmp_path)
        assert "disk full (simulated)" in capsys.readouterr().err


class TestInitInterrupted:
    """Scenario (sad path): the run is interrupted partway; the folder is left empty."""

    @pytest.mark.parametrize("interrupt_on_call", [1, 10])
    def test_the_folder_is_left_empty(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interrupt_on_call: int
    ) -> None:
        calls = 0

        def interrupt_nth(path: Path, events: object) -> None:
            nonlocal calls
            calls += 1
            if calls == interrupt_on_call:
                raise KeyboardInterrupt

        monkeypatch.setattr(init_module, "write_events", interrupt_nth)
        with pytest.raises(KeyboardInterrupt):
            _run(["init", "refunds"], tmp_path)
        assert list(tmp_path.iterdir()) == []


class TestInitReadOnlyFolder:
    """Scenario (sad path): the folder cannot be written to."""

    def test_the_exit_code_is_two(self, tmp_path: Path) -> None:
        folder = tmp_path / "locked"
        folder.mkdir()
        folder.chmod(stat.S_IRUSR | stat.S_IXUSR)
        try:
            if os.access(folder, os.W_OK):
                pytest.skip("directory permissions are not enforced here")
            assert _run(["init", "refunds"], folder) == 2
        finally:
            folder.chmod(stat.S_IRWXU)

    def test_nothing_is_created(self, tmp_path: Path) -> None:
        folder = tmp_path / "locked"
        folder.mkdir()
        folder.chmod(stat.S_IRUSR | stat.S_IXUSR)
        try:
            if os.access(folder, os.W_OK):
                pytest.skip("directory permissions are not enforced here")
            _run(["init", "refunds"], folder)
            leftovers = list(folder.iterdir())
        finally:
            folder.chmod(stat.S_IRWXU)
        assert leftovers == []


class TestInitIsDeterministic:
    """Scenario: two runs in two folders give byte-identical files."""

    def test_refunds_files_match_byte_for_byte(self, tmp_path: Path) -> None:
        first, second = tmp_path / "first", tmp_path / "second"
        first.mkdir()
        second.mkdir()
        _run(["init", "refunds"], first)
        _run(["init", "refunds"], second)
        assert _tree(first) == _tree(second)

    def test_coding_files_match_byte_for_byte(self, tmp_path: Path) -> None:
        first, second = tmp_path / "first", tmp_path / "second"
        first.mkdir()
        second.mkdir()
        _run(["init", "coding"], first)
        _run(["init", "coding"], second)
        assert _tree(first) == _tree(second)


class TestInitNamesTheNextCommand:
    """Scenario: a successful init names the replay command the user runs next."""

    def test_stdout_names_the_replay_command(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _run(["init", "refunds"], tmp_path)
        assert "greenflag replay traces/" in capsys.readouterr().out


class TestUsage:
    """Scenario (sad path): no command, or a command that does not exist."""

    def test_a_bare_invocation_exits_two(self, tmp_path: Path) -> None:
        assert _run([], tmp_path) == 2

    def test_an_unknown_command_exits_two(self, tmp_path: Path) -> None:
        assert _run(["frobnicate"], tmp_path) == 2

    def test_an_unknown_command_prints_usage(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _run(["frobnicate"], tmp_path)
        assert "usage: greenflag" in capsys.readouterr().err


@pytest.mark.parametrize("seed", ["9" * 5000, "9" * 10, "-1", "x", "", "١٢"])
def test_a_bad_seed_exits_two_and_never_raises(
    seed: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # capsys keeps usage text off the log
    assert run_init(["oncall", "--seed", seed], STARTERS, tmp_path) == 2


def test_a_long_seed_says_how_many_digits(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_init(["oncall", "--seed", "9" * 10], STARTERS, tmp_path)
    assert "seed must be 1 to 9 digits" in capsys.readouterr().err
