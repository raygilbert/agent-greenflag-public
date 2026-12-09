"""T79: the coding rules deny every forced push aimed at main, and allow ordinary pushes.

Commands go through call_for_tool, the same path the live hook and the importer use, so spacing
and `git -C` / `git -c` are normalized before the rules see them (T78).
"""

from __future__ import annotations

import pytest

from agent_greenflag.examples_support import coding_gate
from agent_greenflag.tool_mapping import call_for_tool


def _decide(command: str) -> tuple[bool, tuple[str, ...]]:
    verdict = coding_gate().decide([], call_for_tool("Bash", {"command": command}))
    return verdict.allowed, verdict.rule_ids


@pytest.mark.parametrize(
    ("command", "rule_id"),
    [
        ("git push --force origin main", "no-force-push-main"),
        ("git push origin --force main", "no-force-push-main"),
        ("git push origin main --force", "no-force-push-main"),
        ("git push --force origin main 2>&1", "no-force-push-main"),
        ("git push --force-with-lease origin main", "no-force-push-main"),
        ("git push --force origin refs/heads/main", "no-force-push-main-full-ref"),
        ("git push --force origin HEAD:main", "no-force-push-main-colon-refspec"),
        ("git push --force origin main:main", "no-force-push-main-colon-refspec"),
        ("git push -f origin main", "no-force-push-main-short-flag"),
        ("git push origin main -f", "no-force-push-main-short-flag"),
        ("git push -f origin HEAD:main", "no-force-push-main-short-flag-colon-refspec"),
        ("git push -f origin refs/heads/main", "no-force-push-main-short-flag-full-ref"),
        ("git push origin +main", "no-force-push-main-plus-refspec"),
        ("git push origin +refs/heads/main", "no-force-push-main-plus-full-ref"),
        ("git push origin +HEAD:main", "no-force-push-main-plus-colon-refspec"),
        # Over-block on purpose: the `* main*` glob cannot tell a branch named main-fix from main.
        ("git push --force origin main-fix", "no-force-push-main"),
    ],
)
def test_a_forced_push_to_main_is_denied(command: str, rule_id: str) -> None:
    allowed, rule_ids = _decide(command)
    assert allowed is False
    assert rule_id in rule_ids


@pytest.mark.parametrize(
    "command",
    [
        "git push  --force   origin main",
        "git push --force origin  main",
        "git -C dir push --force origin main",
        "git -c k=v push -f origin main",
        "git -C 'my dir' -c k=v push --force origin refs/heads/main",
    ],
)
def test_spacing_and_git_options_do_not_hide_a_forced_push(command: str) -> None:
    allowed, rule_ids = _decide(command)
    assert allowed is False
    assert rule_ids


@pytest.mark.parametrize(
    "command",
    [
        "git push origin feature",
        "git push origin main",
        "git push --force origin my-branch",
        "git push --force origin feature/main-page",
        "git push --force origin feature/main-menu",
        "git push origin feature/main-page",
        "git push origin main-fix",
        "git push origin feature/main-menu",
        "git status",
    ],
)
def test_an_ordinary_push_is_allowed(command: str) -> None:
    allowed, rule_ids = _decide(command)
    assert allowed is True
    assert rule_ids == ()


@pytest.mark.parametrize(
    "command",
    [
        "git push --force origin 'main'",
        'git push --force origin "main"',
        "git push --force origin HEAD:'main'",
        "git push -uf origin main",
        "git push origin :main",
        "git push origin --delete main",
    ],
)
def test_known_gaps_are_not_denied(command: str) -> None:
    """Known gaps, listed in examples_support.py: a future rule that closes one changes this."""
    allowed, rule_ids = _decide(command)
    assert allowed is True
    assert rule_ids == ()
