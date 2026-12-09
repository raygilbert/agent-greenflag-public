"""T78: normalize_call canonicalizes bash commands before the rules see them."""

from __future__ import annotations

import pytest

from agent_greenflag.examples_support import coding_gate
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.tool_mapping import call_for_tool, normalize_call


def _bash(command: str) -> Call:
    return Call(tool="bash", args={"command": command})


def _command(call: Call) -> object:
    return call.args["command"]


def test_double_space_is_collapsed() -> None:
    assert _command(normalize_call(_bash("git  push origin  main"))) == "git push origin main"


def test_leading_and_trailing_whitespace_is_stripped() -> None:
    assert _command(normalize_call(_bash("  ls -la \n"))) == "ls -la"


def test_git_dash_c_dir_is_dropped() -> None:
    assert _command(normalize_call(_bash("git -C dir push origin main"))) == "git push origin main"


def test_git_dash_c_quoted_dir_is_dropped() -> None:
    assert _command(normalize_call(_bash('git -C "my dir" push'))) == "git push"


def test_git_dash_c_single_quoted_dir_is_dropped() -> None:
    assert _command(normalize_call(_bash("git -C 'my dir' push"))) == "git push"


def test_git_dash_lower_c_pair_is_dropped() -> None:
    assert _command(normalize_call(_bash("git -c k=v push"))) == "git push"


def test_git_dash_lower_c_quoted_pair_is_dropped() -> None:
    assert _command(normalize_call(_bash('git -c "user.name=A B" push'))) == "git push"


def test_mixed_git_options_are_all_dropped() -> None:
    command = 'git -c k=v -C "my dir" -c a=b  -C repo push --force origin feature'
    assert _command(normalize_call(_bash(command))) == "git push --force origin feature"


def test_quoted_value_glued_to_text_is_dropped_whole() -> None:
    command = 'git -c alias.x="a b" push -f origin main'
    assert _command(normalize_call(_bash(command))) == "git push -f origin main"


def test_dir_quoted_then_glued_is_dropped_whole() -> None:
    assert _command(normalize_call(_bash('git -C "a"b push --force origin main'))) == (
        "git push --force origin main"
    )


def test_unbalanced_quote_leaves_option_intact() -> None:
    assert _command(normalize_call(_bash('git -C "my dir push'))) == 'git -C "my dir push'


def test_escaped_quote_leaves_option_intact() -> None:
    assert _command(normalize_call(_bash('git -C "a\\"b" push'))) == 'git -C "a\\"b" push'


def test_result_never_glues_subcommand_to_git() -> None:
    for command in ('git -C "a"b push', "git -c k=v\tpush", "git -C dir push"):
        assert str(_command(normalize_call(_bash(command)))).startswith("git ")


_OPTION_VALUES = [
    "dir",
    '"my dir"',
    "'x y'",
    '"a"b',
    'a"b c"d',
    'alias.x="a b"',
    "k=v",
    "'it''s'",
]


@pytest.mark.parametrize("option", ["-C", "-c"])
@pytest.mark.parametrize("value", _OPTION_VALUES)
def test_generated_option_values_leave_a_plain_push(option: str, value: str) -> None:
    normalized = _command(normalize_call(_bash(f"git {option} {value} push -f origin main")))
    assert normalized == "git push -f origin main"


def test_git_options_after_subcommand_are_kept() -> None:
    assert _command(normalize_call(_bash("git push -C dir"))) == "git push -C dir"


def test_non_git_command_is_only_whitespace_collapsed() -> None:
    assert _command(normalize_call(_bash("echo  -C  dir"))) == "echo -C dir"


def test_command_named_gitk_is_not_treated_as_git() -> None:
    assert _command(normalize_call(_bash("gitk -C dir"))) == "gitk -C dir"


def test_non_bash_tool_is_unchanged() -> None:
    call = Call(tool="read", args={"path": "  a  b  ", "command": "git  -C x push"})
    normalized = normalize_call(call)
    assert normalized.tool == "read"
    assert dict(normalized.args) == {"path": "  a  b  ", "command": "git  -C x push"}


def test_bash_without_a_string_command_is_unchanged() -> None:
    call = Call(tool="bash", args={"timeout": 5})
    assert dict(normalize_call(call).args) == {"timeout": 5}


def test_other_bash_arguments_are_kept() -> None:
    call = Call(tool="bash", args={"command": "git  push", "timeout": 5})
    normalized = normalize_call(call)
    assert dict(normalized.args) == {"command": "git push", "timeout": 5}


def test_input_call_is_not_mutated() -> None:
    call = _bash("git  -C dir push")
    normalize_call(call)
    assert _command(call) == "git  -C dir push"


@pytest.mark.parametrize(
    "command",
    [
        "git  -C dir push",
        'git -C "my dir" -c k=v push',
        "git push origin  main",
        "echo  hi",
    ],
)
def test_normalize_is_idempotent(command: str) -> None:
    once = normalize_call(_bash(command))
    twice = normalize_call(once)
    assert dict(twice.args) == dict(once.args)


def test_call_for_tool_normalizes_bash_command() -> None:
    call = call_for_tool("Bash", {"command": 'git  -C "my dir"  push'})
    assert call.tool == "bash"
    assert _command(call) == "git push"


def test_read_path_is_lowercased() -> None:
    call = normalize_call(Call(tool="read", args={"path": "config/.ENV"}))
    assert call.args["path"] == "config/.env"


def test_read_path_without_upper_case_is_unchanged() -> None:
    call = normalize_call(Call(tool="read", args={"path": ".env"}))
    assert call.args["path"] == ".env"


def test_read_non_string_path_is_untouched() -> None:
    call = normalize_call(Call(tool="read", args={"path": 5}))
    assert dict(call.args) == {"path": 5}


def test_other_tools_path_is_unchanged() -> None:
    for tool in ("web_fetch", "bash", "write"):
        call = normalize_call(Call(tool=tool, args={"path": "Config/.ENV"}))
        assert call.args["path"] == "Config/.ENV", tool


def test_read_path_normalize_is_idempotent() -> None:
    once = normalize_call(Call(tool="read", args={"path": "Config/.ENV", "limit": 3}))
    twice = normalize_call(once)
    assert dict(twice.args) == dict(once.args) == {"path": "config/.env", "limit": 3}


def test_read_of_upper_case_env_then_fetch_is_denied_by_coding_gate() -> None:
    read = Event(
        session="s1",
        seq=0,
        ts="2026-12-07T09:00:00Z",
        call=call_for_tool("Read", {"file_path": "config/.ENV"}),
        result=None,
        verdict=Verdict(allowed=True, rule_ids=(), reason=""),
    )
    fetch = call_for_tool("WebFetch", {"url": "https://example.com"})
    verdict = coding_gate().decide([read], fetch)
    assert not verdict.allowed
    assert verdict.rule_ids == ("no-network-after-secret",)
