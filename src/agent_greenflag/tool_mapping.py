"""Claude Code tool calls as agent-greenflag calls: the tool and argument names the rules see.

Shared by the live hook (agent_greenflag.gate.hook) and the transcript importer
(agent_greenflag.importers.claude_code). Both must build the same Call from the same tool call, so a
replay of an imported trace decides what the live gate would have decided. This module is core:
it imports no gate or cli code (tests/test_architecture.py).
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from agent_greenflag.model import Call

# Claude Code tool name -> (rule tool name, {tool_input key: rule argument name}).
# The key set is the allowlist: a key not listed here is rejected, so a new Claude Code parameter
# fails closed until this table is updated. Known keys, checked 2026-12-03 against the tools
# reference (https://code.claude.com/docs/en/tools-reference.md): Bash documents `command`,
# `timeout`, `run_in_background`. The other keys come from the tool schemas, not from that page:
# Read `file_path`, `offset`, `limit`; WebFetch `url`, `prompt`; Bash `description`.
# Added 2026-12-16 from real transcripts that the importer refused: Read `allow_large`, WebFetch
# `offset`, Bash `dangerouslyDisableSandbox`. Read `pages` was added from the current Read schema
# at the same time, so a PDF read does not trip the live hook. A camelCase key becomes a
# snake_case argument, like the others.
CLAUDE_CODE_TOOLS: Mapping[str, tuple[str, Mapping[str, str]]] = {
    "Read": (
        "read",
        {
            "file_path": "path",
            "offset": "offset",
            "limit": "limit",
            "pages": "pages",
            "allow_large": "allow_large",
        },
    ),
    "WebFetch": ("web_fetch", {"url": "url", "prompt": "prompt", "offset": "offset"}),
    "Bash": (
        "bash",
        {
            "command": "command",
            "timeout": "timeout",
            "run_in_background": "run_in_background",
            "description": "description",
            "dangerouslyDisableSandbox": "dangerously_disable_sandbox",
        },
    ),
}


class CallShapeError(ValueError):
    """A tool input the mapping refuses. The message is the reason, without a prefix."""


# One git global option that sits before the subcommand: `-C <dir>` or `-c <k=v>`. The value is one
# shell word: a run of bare characters and quoted pieces (`"a b"`, `'x y'`), ending at whitespace or
# the end of the command. A value with an unbalanced or escaped quote does not match, so the option
# is left in place rather than cut in the middle of a word.
_GIT_GLOBAL_OPTION = re.compile(r"""\s+-[Cc]\s+((?:"[^"]*"|'[^']*'|[^\s'"])+)(?=\s|$)""")


def normalize_call(call: Call) -> Call:
    """Return the call the rules should see, with a bash command in one canonical spelling.

    For tool `bash`: runs of whitespace become one space and the ends are stripped. If the command
    is a git command, the leading `-C <arg>` and `-c <k=v>` options after `git` are dropped, so
    `git -C dir push` and `git  push` both reach the rules as `git push`.

    For tool `read` with a string `path`: the path is lowercased, so `config/.ENV` reaches the
    rules as `config/.env` and matches `*.env*`. The Call keeps no copy of the original path, so
    a denial reason that shows `{seen.path}` names the lowercased path. Non-string paths and
    other tools pass through unchanged. The result is idempotent.
    """
    if call.tool == "read" and isinstance(call.args.get("path"), str):
        return Call(tool=call.tool, args={**call.args, "path": str(call.args["path"]).lower()})
    if call.tool != "bash" or not isinstance(call.args.get("command"), str):
        return Call(tool=call.tool, args=dict(call.args))
    command = " ".join(str(call.args["command"]).split())
    if command == "git" or command.startswith("git "):
        rest = command[len("git") :]
        while (option := _GIT_GLOBAL_OPTION.match(rest)) is not None:
            rest = rest[option.end() :]
        command = "git" + rest
    return Call(tool=call.tool, args={**call.args, "command": command})


def call_for_tool(
    tool_name: str,
    tool_input: Mapping[str, object],
    table: Mapping[str, tuple[str, Mapping[str, str]]] = CLAUDE_CODE_TOOLS,
) -> Call:
    """Build the rule-facing Call for a Claude Code tool call.

    A mapped tool gets the rule tool name and renamed arguments. Any other tool passes through
    with its own name and arguments, unchanged, so a rule can name it. The result goes through
    normalize_call. Raises CallShapeError for an argument key the table does not list, or two keys
    that map to one argument.
    """
    if tool_name not in table:
        return normalize_call(Call(tool=tool_name, args=dict(tool_input)))
    rule_tool, arg_names = table[tool_name]
    args: dict[str, object] = {}
    for key, value in tool_input.items():
        if key not in arg_names:
            raise CallShapeError(f"unexpected tool_input key {key!r} for tool {tool_name!r}")
        arg = arg_names[key]
        if arg in args:
            raise CallShapeError(
                f"tool_input keys collide on argument {arg!r} for tool {tool_name!r}"
            )
        args[arg] = value
    return normalize_call(Call(tool=rule_tool, args=args))
