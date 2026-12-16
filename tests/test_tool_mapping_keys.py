"""Tool parameters seen in real Claude Code transcripts map to rule arguments."""

from __future__ import annotations

import pytest

from agent_greenflag.tool_mapping import CallShapeError, call_for_tool


@pytest.mark.parametrize(
    ("tool", "tool_input", "rule_tool", "args"),
    [
        (
            "Read",
            {"file_path": "a.pdf", "pages": "1-5"},
            "read",
            {"path": "a.pdf", "pages": "1-5"},
        ),
        (
            "Read",
            {"file_path": "big.log", "allow_large": True},
            "read",
            {"path": "big.log", "allow_large": True},
        ),
        (
            "WebFetch",
            {"url": "https://example.com", "prompt": "p", "offset": 2},
            "web_fetch",
            {"url": "https://example.com", "prompt": "p", "offset": 2},
        ),
        (
            "Bash",
            {"command": "ls", "dangerouslyDisableSandbox": True},
            "bash",
            {"command": "ls", "dangerously_disable_sandbox": True},
        ),
    ],
)
def test_a_known_parameter_maps_to_its_argument(
    tool: str, tool_input: dict[str, object], rule_tool: str, args: dict[str, object]
) -> None:
    call = call_for_tool(tool, tool_input)
    assert call.tool == rule_tool
    assert call.args == args


def test_an_unknown_parameter_is_still_refused() -> None:
    with pytest.raises(CallShapeError, match="unexpected tool_input key 'nope' for tool 'Bash'"):
        call_for_tool("Bash", {"command": "ls", "nope": 1})
