"""STORY-010: every command's --help has a runnable Example, and the examples really run."""

from __future__ import annotations

import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from agent_greenflag.cli import main
from agent_greenflag.cli_help import (
    COMMAND_HELP,
    FAIL_CLOSED_HELP_COMMANDS,
    VALUE_OPTIONS,
    asks_for_help,
    usage,
)

RUN_ORDER = (
    "init",
    "import",
    "replay",
    "hook",
    "serve",
    "check",
    "lint",
    "test",
    "diff",
    "learn",
    "review",
    "mark",
    "discover",
)
EXPECTED_EXIT = {
    "init": 0,
    "import": 0,
    "replay": 1,
    "hook": 2,
    "serve": 0,
    "check": 0,
    "lint": 0,
    "test": 0,
    "diff": 0,
    "learn": 0,
    "review": 0,
    "mark": 0,
    "discover": 0,
}
SUBPROCESS_TIMEOUT_SECONDS = 60
TRANSCRIPT_LINE = (
    '{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t0", '
    '"name": "Read", "input": {"file_path": "README.md"}}]}}\n'
)


def _console(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run the CLI as a child process with stdin closed, so a read gets end-of-file."""
    return subprocess.run(
        [sys.executable, "-m", "agent_greenflag.cli", *args],
        cwd=cwd,
        input="",
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )


def _example_words(command: str) -> list[str]:
    """The words of the Example line in a command's help, e.g. ['greenflag', 'init', 'refunds']."""
    lines = COMMAND_HELP[command].splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "Example:")
    return shlex.split(lines[start + 1].strip())


@pytest.fixture(scope="module")
def example_runs(
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[str, subprocess.CompletedProcess[str]]:
    """Run each documented example in one empty folder, in RUN_ORDER, as a user would."""
    folder = tmp_path_factory.mktemp("examples")
    (folder / "session.jsonl").write_text(TRANSCRIPT_LINE)
    return {command: _console(_example_words(command)[1:], folder) for command in RUN_ORDER}


class TestDocumentedExamples:
    """Scenario: each Example line in --help runs as written, in order, from an empty folder."""

    def test_the_example_names_its_own_command(self) -> None:
        assert _example_words("serve")[:2] == ["greenflag", "serve"]

    @pytest.mark.parametrize("command", RUN_ORDER)
    def test_the_example_exits_with_its_documented_code(
        self, command: str, example_runs: dict[str, subprocess.CompletedProcess[str]]
    ) -> None:
        assert example_runs[command].returncode == EXPECTED_EXIT[command]


class TestTopLevelHelp:
    """Scenario: greenflag --help and bare greenflag list every command."""

    def test_long_flag_exits_zero(self) -> None:
        with pytest.raises(SystemExit) as exc:
            main(["--help"])
        assert exc.value.code == 0

    def test_short_flag_exits_zero(self) -> None:
        with pytest.raises(SystemExit) as exc:
            main(["-h"])
        assert exc.value.code == 0

    def test_help_lists_each_command_once_in_order(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit):
            main(["--help"])
        out = capsys.readouterr().out
        listed = [line.split()[0] for line in out.splitlines() if line.startswith("  ")]
        assert listed == list(COMMAND_HELP)

    def test_bare_invocation_exits_two(self) -> None:
        assert main([]) == 2

    def test_bare_invocation_prints_the_same_listing_to_stderr(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        main([])
        assert capsys.readouterr().err == usage() + "\n"


class TestCommandHelp:
    """Scenario: --help on a command prints its entry to stdout and exits 0."""

    @pytest.mark.parametrize(
        "command", [c for c in RUN_ORDER if c not in FAIL_CLOSED_HELP_COMMANDS]
    )
    def test_help_exits_zero(self, command: str) -> None:
        with pytest.raises(SystemExit) as exc:
            main([command, "--help"])
        assert exc.value.code == 0

    def test_help_prints_the_entry_to_stdout(self, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit):
            main(["replay", "-h"])
        assert capsys.readouterr().out == COMMAND_HELP["replay"].rstrip("\n") + "\n"

    def test_init_help_writes_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        with pytest.raises(SystemExit):
            main(["init", "--help"])
        assert not (tmp_path / "rules").exists()


class _StdinMustNotBeRead:
    """Stands in for stdin. Any read fails the test, so help must return before reading it."""

    def read(self, size: int = -1) -> str:
        raise AssertionError("help read stdin")

    def readline(self, size: int = -1) -> str:
        raise AssertionError("help read stdin")


class TestHookHelpFailsClosed:
    """Scenario: hook help exits 2 on stderr, so a mistyped hook command never allows a call."""

    @pytest.mark.parametrize(
        "args", [["hook", "-h"], ["hook", "--help"], ["hook", "--post", "--help"]]
    )
    def test_help_exits_two(self, args: list[str]) -> None:
        with pytest.raises(SystemExit) as exc:
            main(args)
        assert exc.value.code == 2

    def test_help_goes_to_stderr_not_stdout(self, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit):
            main(["hook", "--help"])
        assert capsys.readouterr().out == ""

    def test_help_says_the_exit_is_deliberate(self, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit):
            main(["hook", "--help"])
        assert "a mistyped hook command must never allow a call" in capsys.readouterr().err

    def test_help_does_not_read_stdin(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "stdin", _StdinMustNotBeRead())
        with pytest.raises(SystemExit) as exc:
            main(["hook", "--help"])
        assert exc.value.code == 2

    def test_help_loads_no_traces(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(tmp_path)
        with pytest.raises(SystemExit):
            main(["hook", "--help"])
        assert not (tmp_path / "traces").exists()

    def test_unknown_flag_exits_two(self, tmp_path: Path) -> None:
        assert _console(["hook", "--bogus"], tmp_path).returncode == 2


class TestValueOptionsReachTheAdapter:
    """Scenario: a help flag used as an option's value is not help; the adapter rejects it."""

    def test_hook_rules_with_help_flag_exits_two(self, tmp_path: Path) -> None:
        assert _console(["hook", "--rules", "-h"], tmp_path).returncode == 2

    def test_hook_rules_with_help_flag_is_an_argparse_error(self, tmp_path: Path) -> None:
        assert "expected one argument" in _console(["hook", "--rules", "-h"], tmp_path).stderr

    def test_replay_traces_with_help_flag_exits_two(self, tmp_path: Path) -> None:
        assert _console(["replay", "--traces", "-h"], tmp_path).returncode == 2


VALUE_OPTION_PAIRS = [(cmd, opt) for cmd, opts in VALUE_OPTIONS.items() for opt in sorted(opts)]


class TestValueOptionsAreDocumented:
    """Scenario: every value-taking option is named in its command's help."""

    @pytest.mark.parametrize(("command", "option"), VALUE_OPTION_PAIRS)
    def test_value_option_is_in_the_help(self, command: str, option: str) -> None:
        assert option in COMMAND_HELP[command]


class TestAsksForHelp:
    """Scenario: a help flag asks for help only as an option, not as a value and not after --."""

    def test_long_flag_asks_for_help(self) -> None:
        assert asks_for_help("hook", ["--help"]) is True

    def test_short_flag_after_options_asks_for_help(self) -> None:
        assert asks_for_help("hook", ["--rules", "rules/x.dw", "-h"]) is True

    def test_help_after_a_flag_asks_for_help(self) -> None:
        assert asks_for_help("hook", ["--post", "--help"]) is True

    def test_help_after_separator_is_left_to_the_upstream(self) -> None:
        assert asks_for_help("serve", ["--", "--help"]) is False

    def test_no_flag_does_not_ask_for_help(self) -> None:
        assert asks_for_help("hook", ["--rules", "rules/x.dw"]) is False

    def test_help_as_a_rules_value_is_not_help(self) -> None:
        assert asks_for_help("hook", ["--rules", "-h"]) is False

    def test_help_as_a_session_value_is_not_help(self) -> None:
        assert asks_for_help("serve", ["--session", "--help"]) is False


class TestHelpText:
    """Scenario: the help text is plain ASCII and covers every command."""

    def test_every_command_has_an_entry(self) -> None:
        assert list(COMMAND_HELP) == list(RUN_ORDER)

    def test_help_text_is_plain_ascii(self) -> None:
        assert (usage() + "".join(COMMAND_HELP.values())).isascii()
