"""Help text for the agent-greenflag CLI: one entry per command, plus the command list.

Each entry starts with the command's one-line purpose, then usage, options, and one `Example:`
line. The example runs as written from an empty folder, after the examples of the commands before
it (tests/test_help.py runs them in that order). The first line of an entry is its listing line.

cli.main decides when to show help, before any adapter reads stdin or loads rules. Only
agent_greenflag.cli imports this module. It holds text only.
"""

from __future__ import annotations

import difflib
from collections.abc import Mapping, Sequence

HELP_FLAGS = ("-h", "--help")
VERSION_FLAGS = ("-V", "--version")
ARGS_SEPARATOR = "--"
# Commands whose help exits 2 on stderr, so a mistyped hook command can never allow a call.
FAIL_CLOSED_HELP_COMMANDS = frozenset({"hook"})
# Options that take a value. A help flag right after one of these is that option's value.
VALUE_OPTIONS: Mapping[str, frozenset[str]] = {
    "init": frozenset({"--seed"}),
    "import": frozenset({"--traces"}),
    "replay": frozenset({"--rules", "--traces"}),
    "hook": frozenset({"--rules", "--traces", "--strict"}),
    "serve": frozenset({"--rules", "--traces", "--session", "--strict"}),
    "check": frozenset({"--rules", "--properties", "--tools", "--depth", "--timeout", "--out"}),
    "lint": frozenset({"--rules", "--tools", "--properties", "--format", "--depth", "--timeout"}),
    "test": frozenset({"--rules", "--format"}),
    "diff": frozenset({"--traces", "--tools", "--depth", "--timeout", "--out", "--format"}),
    "learn": frozenset({"--rules", "--properties", "--tools", "--depth", "--timeout", "--out"}),
    "review": frozenset(
        {
            "--rules",
            "--by",
            "--name",
            "--traces",
            "--properties",
            "--tools",
            "--depth",
            "--timeout",
        }
    ),
    "mark": frozenset({"--kind", "--note", "--traces"}),
    "discover": frozenset({"--json-schema", "--mcp-tools", "--openapi", "--out", "--timeout"}),
}

COMMAND_HELP: Mapping[str, str] = {
    "init": """\
Write an example's starter rules, data files and traces into this folder.

Usage: greenflag init <example> [--seed N]

Arguments:
  example        refunds, coding or oncall. Writes rules/<example>.dw, properties.yaml,
                 tools.yaml and traces/ (50 sessions); oncall also writes interventions.jsonl.
                 Refuses to overwrite an existing file.

Options:
  --seed N       oncall only: the data set to write (default 1; 2 is the held-out one,
                 laid out differently)
  -h, --help     show this help and exit

Exit codes: 0 written, 2 refused.

Example:
  greenflag init refunds
""",
    "import": """\
Turn a Claude Code session transcript into a trace that replay can read.

Usage: greenflag import TRANSCRIPT [--traces DIR]

Arguments:
  TRANSCRIPT     a Claude Code session transcript, a .jsonl file. The trace is named for its
                 session id, or for the file name when the transcript has none.

Options:
  --traces DIR   folder to write the trace into (default: traces/). An existing trace for the
                 same session is never replaced.
  -h, --help     show this help and exit

Exit codes: 0 trace written, 2 refused (the path is printed on success).

Example:
  greenflag import session.jsonl
""",
    "replay": """\
Run past sessions through the current rules and list what would be blocked.

Usage: greenflag replay [TRACES] [--rules PATH]

Arguments:
  TRACES         folder of <session>.jsonl trace files (default: traces/)

Options:
  --traces PATH  the same as TRACES; give one or the other, not both
  --rules PATH   a .dw rule file, or a folder of them (default: rules/)
  -h, --help     show this help and exit

A session is clean when it has no recorded denial and interventions.jsonl (read from the
current folder, if present) does not label it an incident.

Exit codes: 0 nothing blocked, 1 some session would be blocked, 2 cannot run.

Example:
  greenflag replay traces/
""",
    "hook": """\
Decide a Claude Code tool call from the hook JSON on stdin (PreToolUse).

Usage: greenflag hook [--post] [--strict MODEL] [--rules PATH] [--traces DIR]

Claude Code runs this as a hook and writes one JSON object to stdin. Exit 0 allows the call.
Exit 2 denies it and writes the reason to stderr. Any error denies, so with no input it exits 2.
This help also exits 2, on stderr, on purpose: a mistyped hook command must never allow a call.

Options:
  --strict MODEL validate against tools.yaml on both pre and post hooks
  --post         record a PostToolUse result instead of deciding a call
  --rules PATH   a .dw rule file, or a folder of them (default: rules/)
  --traces DIR   folder of <session>.jsonl trace files (default: traces/)
  -h, --help     show this help and exit

Example:
  greenflag hook --rules rules/refunds.dw --traces traces/
""",
    "serve": """\
Run the gate as an MCP stdio proxy in front of one MCP server.

Usage: greenflag serve [--strict MODEL] [--rules PATH] [--traces DIR] [--session ID] -- COMMAND...

The MCP client talks to agent-greenflag on stdin and stdout. COMMAND, after --, is the MCP server
that agent-greenflag starts. Each tools/call is decided before it is forwarded. The example uses cat
as the server. cat only echoes its input, so the example checks the wiring, not a real server.

Options:
  --rules PATH   a .dw rule file, or a folder of them (default: rules/)
  --traces DIR   folder of <session>.jsonl trace files (default: traces/)
  --strict MODEL validate calls and results using this tool model before trusting them
  --session ID   session id, 1 to 64 letters, digits, '_' or '-' (default: a generated id)
  -h, --help     show this help and exit

Example:
  greenflag serve --rules rules/refunds.dw --traces traces/ -- cat
""",
    "check": """\
Prove every property against the current rules, or print a confirmed counterexample.

Usage: greenflag check [--identity] [--rules PATH] [--properties FILE] [--tools FILE] [--depth N]
                        [--timeout SECONDS] [--out DIR]

Options:
  --rules PATH       a .dw rule file, or a folder of them (default: rules/)
  --identity         print policy and model fingerprints for comparison with strict traces
  --properties FILE  what must never happen (default: properties.yaml)
  --tools FILE       the tool model the proof is made under (default: tools.yaml)
  --depth N          most calls to search, 1 to 32 (default: 8)
  --timeout SECONDS  time per property, shared across depths (default: 60)
  --out DIR          folder for counterexample traces (default: counterexamples/)
  -h, --help         show this help and exit

Exit codes: 0 every property proved, 1 a counterexample was found and confirmed, 2 cannot
decide or cannot run. A timeout is never a proof.

A proof assumes every call's arguments are present and match their tools.yaml types. Use --strict
on the gate to enforce that assumption.

Example:
  greenflag check --depth 8
""",
    "lint": """\
Find mistakes in the rules, tools.yaml and properties.yaml without running an agent or a proof.

Usage: greenflag lint [--rules PATH] [--tools FILE] [--properties FILE] [--format human|json]
                      [--warnings-as-errors] [--deep [--depth N] [--timeout SECONDS]]

Options:
  --rules PATH          a .dw rule file, or a folder of them (default: rules/)
  --tools FILE          the tool model to check names and types against (default: tools.yaml)
  --properties FILE     the properties to check (default: properties.yaml)
  --format FORMAT       human (default) or json: the same findings, json with schema_version
  --warnings-as-errors  exit 1 on a warning too
  --deep                also ask the solver, within the depth, whether each tool a forbid rule
                        restricts can run and whether each forbid rule changes any decision
  --depth N             --deep only: most calls to search, 1 to 32 (default: 8)
  --timeout SECONDS     --deep only: time per solver question (default: 60)
  -h, --help            show this help and exit

Every finding has a code (GF101 and up), the file and line, the rule or property, and a fix.
All findings are collected in one run, across files. A default tools.yaml or properties.yaml that
is missing skips the checks that need it and says so; a file named on the command line must
exist, and --deep needs tools.yaml. The fast path never loads the solver. Nothing is written.

Exit codes: 0 no errors, 1 an error (or a warning with --warnings-as-errors), 2 cannot run, or
--deep could not decide a question (a timeout is never reported as redundant or unreachable).

Example:
  greenflag lint
""",
    "test": """\
Run policy test scenarios: given these earlier calls, this call must be allowed or denied.

Usage: greenflag test [PATH] [--rules PATH] [--format text|json]

Arguments:
  PATH           a suite file, or a folder searched for .yaml and .yml files
                 (default: policy-tests/)

Options:
  --rules PATH   a .dw rule file, or a folder of them (default: rules/)
  --format F     text or json (default: text). json prints one document with every
                 scenario's result and the totals.
  -h, --help     show this help and exit

Each scenario starts from an empty history. Its history steps run in order through the same
rules, and a step's result counts only once the step is allowed. A denied history step fails
the scenario. Times come only from the file (`at`), never from the clock. No agent, tool or
solver runs, and nothing is written. File format: docs/RULES.md, "Policy tests".

Exit codes: 0 all passed, 1 a scenario failed, 2 invalid input, nothing found or engine error.

Example:
  greenflag test policy-tests/ --rules rules/
""",
    "diff": """\
Show whether a rule change makes the rules more or less permissive, over recorded sessions.

Usage: greenflag diff OLD NEW [--traces DIR]
       greenflag diff OLD NEW --prove [--tools FILE] [--depth N] [--timeout SECONDS]
                      [--out DIR] [--format human|json]

Arguments:
  OLD             the current rules: a .dw rule file, or a folder of them
  NEW             the changed rules: a .dw rule file, or a folder of them

Options:
  --traces DIR    folder of <session>.jsonl trace files (default: traces/)
  --prove         search every session up to the depth with the solver instead of reading
                  traces (cannot be combined with --traces)
  --tools FILE    with --prove: the tool model (default: tools.yaml)
  --depth N       with --prove: calls to search, 1 to 32 (default 8)
  --timeout S     with --prove: seconds for the whole comparison, shared by both directions
                  and every depth (default 60)
  --out DIR       with --prove: write each confirmed example as a trace,
                  DIR/newly-allowed.jsonl and DIR/newly-denied.jsonl, deleting a stale one
  --format F      with --prove: human (default) or json (versioned, schema_version 1)
  -h, --help      show this help and exit

Each session's calls are replayed through OLD and through NEW. Recorded verdicts are ignored.
Prints the first differing call of each session, the rules added, removed or changed, and one
summary line. The summary gives the sessions and calls replayed, even when nothing changed.
Nothing is written.

With --prove, the solver searches two directions by increasing length: newly allowed (OLD
denies the last call, NEW allows it) and newly denied (the reverse). Every earlier call is
allowed by both, with the same arguments, results and times. Each example is confirmed through
both rule sets before it is printed. Each direction ends found, none within the depth, or
unknown (timeout, an expression the solver cannot encode, or an unconfirmed example); unknown
is never none. EQUIVALENT means no difference within the depth under the model, not a proof
beyond it. A changed rule id or message alone is not a change.

Exit codes: 0 no change (with --prove: equivalent within the depth), 1 a call or a rule changed
(with --prove: a difference in each direction is either found or ruled out), 2 cannot run or,
with --prove, a direction is unknown (confirmed examples are still printed).

Example:
  greenflag diff rules/refunds.dw rules/refunds.dw
  greenflag diff rules/refunds.dw rules/refunds.dw --prove --depth 2
""",
    "learn": """\
Propose rules from traces, each with its evidence and the prover's verdict.

Usage: greenflag learn [TRACES] [--rules PATH] [--properties FILE] [--tools FILE] [--depth N]
                        [--timeout SECONDS] [--out DIR]

Arguments:
  TRACES             folder of <session>.jsonl trace files (default: traces/)

Options:
  --rules PATH       a .dw rule file, or a folder of them (default: rules/)
  --properties FILE  what must never happen (default: properties.yaml)
  --tools FILE       the tool model the proof is made under (default: tools.yaml)
  --depth N          most calls to search, 1 to 32 (default: 8)
  --timeout SECONDS  time per candidate, shared by its prover calls (default: 60)
  --out DIR          the proposals folder, named proposals (default: proposals/)
  -h, --help         show this help and exit

Only rules the prover verified are written, one proposals/<id>.json each. Sessions marked as
incidents in interventions.jsonl are not used as clean evidence, and learn says how many.

Exit codes: 0 done (also with no proposals), 2 cannot run.

Example:
  greenflag learn traces/
""",
    "review": """\
List the rule proposals and record approve or reject, with who decided and when.

Usage: greenflag review [--rules PATH]
       greenflag review approve ID [--by NAME] [--name RULE_ID] [--rules PATH]
                                    [--traces DIR] [--properties FILE] [--tools FILE]
                                    [--depth N] [--timeout SECONDS]
       greenflag review reject ID [--by NAME] [--rules PATH]

Arguments:
  ID                 a proposal id, as listed by `greenflag review`

Options:
  --by NAME          who decided (default: the OS login)
  --name RULE_ID     approve: the id for the written rule, so a denial reads "Denied by RULE_ID"
                     (default: the proposal id)
  --rules PATH       the rules folder (default: rules/)
  --traces DIR       approve re-verifies against these traces (default: traces/)
  --properties FILE  what must never happen (default: properties.yaml)
  --tools FILE       the tool model the proof is made under (default: tools.yaml)
  --depth N          most calls to search, 1 to 32 (default: 8)
  --timeout SECONDS  time for the re-verification (default: 60)
  -h, --help         show this help and exit

With no action it lists the open proposals. Approve re-verifies the rule, then writes it to
rules/learned.dw. Every decision is logged in proposals/decisions.jsonl.

Exit codes: 0 done, 2 cannot run (unknown id, rules changed since the proposal).

Example:
  greenflag review
  greenflag review approve ID --by ana
  greenflag review approve ID --by ana --name never-restart-twice
""",
    "mark": """\
Record that a person stepped in on a session: an incident, a reversal or an override.

Usage: greenflag mark SESSION [--kind KIND] [--note TEXT] [--traces DIR]
       greenflag mark --list

Arguments:
  SESSION        the session id: the name of a <session>.jsonl trace file, without .jsonl

Options:
  --kind KIND    incident, reversed or overridden (default: incident)
  --note TEXT    a short note, up to 500 characters, no control characters
  --traces DIR   folder of <session>.jsonl trace files (default: traces/)
  --list         print the marks in interventions.jsonl, one per line: session, kind, note.
                 Takes no SESSION, --kind, --note or --traces.
  -h, --help     show this help and exit

Writes one line to interventions.jsonl in the current folder. learn and replay read the
incident marks. Marking a session with a kind it already has changes nothing, and says so when
the new note differs from the stored one. An empty note is no note. The trace is
checked for existence only: its contents are not read. --list reads the file only, and
prints "nothing is marked yet" when it is missing or empty.

Exit codes: 0 marked (or already marked, or listed), 2 cannot run (unknown session, bad kind or
note, SESSION missing without --list, --list with another option, unreadable
interventions.jsonl).

Example:
  greenflag mark session --note "restarted by hand"
""",
    "discover": """\
Generate a reviewable tools.yaml from existing tool definitions, and report what it cannot carry.

Usage: greenflag discover --json-schema PATH [options]
       greenflag discover --mcp-tools FILE [options]
       greenflag discover --openapi FILE [options]
       greenflag discover --demo [options]
       greenflag discover --mcp [options] -- COMMAND [ARGS...]

Sources (exactly one):
  --json-schema PATH  a JSON Schema file for one tool's arguments (the tool is named for the
                      file), or a folder of them (every *.json directly inside)
  --mcp-tools FILE    a saved MCP tools/list result, its JSON-RPC response, or a JSON list of
                      pages; reads inputSchema and outputSchema
  --openapi FILE      a local OpenAPI 3.0 or 3.1 document, JSON or YAML; one tool per
                      operationId. Remote references are never fetched.
  --demo              list tools from the bundled sample MCP server
  --mcp               start COMMAND (no shell) as a stdio MCP server, list its tools through
                      every page and stop it. tools/call is never sent.

Options:
  --out FILE          write here instead of stdout. Refuses an existing file.
  --force             with --out: replace an existing file (manual edits in it are lost)
  --allow-lossy       write an approximation when something could not be carried (exit 1)
  --timeout SECONDS   --mcp or --demo: time for the whole exchange (default: 30)
  -h, --help          show this help and exit

Optional, nullable, enum and range constraints keep the field with its base type; arrays,
unions, untyped values and open objects are omitted. Each loss is a line on stderr naming the
tool, the source location and the consequence. Nothing is written for a refused run, an existing
file is never left half written, and the output never has ensures: keep those in a file of your
own. docs/DISCOVER.md lists every mapping.

Exit codes: 0 written with no known loss, 1 written as an approximation (--allow-lossy), 2
nothing written: a known loss without --allow-lossy, invalid input, a transport error, or an
existing --out without --force.

Example:
  greenflag discover --demo
""",
}


def asks_for_help(command: str, args: Sequence[str]) -> bool:
    """True when a help flag is an option of `command`. Not when it is a value, or after `--`.

    A value-taking option consumes the next word, so `hook --rules -h` is not a help request.
    That call falls through to the adapter, which rejects it.
    """
    value_options = VALUE_OPTIONS[command]
    expects_value = False
    for arg in args:
        if expects_value:
            expects_value = False
        elif arg == ARGS_SEPARATOR:
            return False
        elif arg in value_options:
            expects_value = True
        elif arg in HELP_FLAGS:
            return True
    return False


def unknown_command_line(command: str) -> str:
    """The first line for an unknown command. It names the closest command when one is close."""
    matches = difflib.get_close_matches(command, list(COMMAND_HELP), n=1)
    hint = f" Did you mean {matches[0]!r}?" if matches else ""
    return f"agent-greenflag: unknown command {command!r}.{hint}"


def purpose(command: str) -> str:
    """The one-line purpose of a command: the first line of its help."""
    return COMMAND_HELP[command].splitlines()[0]


def usage() -> str:
    """The top-level usage: the command names, one line each. Printed for --help and bare runs."""
    names = ",".join(COMMAND_HELP)
    lines = [f"usage: greenflag {{{names}}} [args]", "", "Commands:"]
    lines += [f"  {command:<8} {purpose(command)}" for command in COMMAND_HELP]
    lines += ["", "Run `greenflag <command> --help` for a command's options and an example."]
    lines += ["Run `greenflag --version` for the installed version."]
    return "\n".join(lines)
