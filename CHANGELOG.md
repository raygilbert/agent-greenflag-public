# Changelog

Each release of agent-greenflag is listed here, newest first. The version in `pyproject.toml` matches the release tag.

See [implementation status and remaining limits](STATUS.md) for the first six public reports.

## 0.3.5 (2026-12-30)

- `greenflag discover` now reports required fields missing from schema properties, including nested and referenced definitions. It preserves existing output by default. Use `--allow-lossy` to omit these fields with a warning and exit code 1.
- `greenflag test` now rejects duplicate scenario names across files before any scenario runs. Text and JSON errors identify both file locations.
- Community contributions now use issue forms. Please report security concerns privately.

## 0.3.4 (2026-12-28)

- Added an animated README demonstration showing how Greenflag detects a refund policy regression, produces a counterexample and verifies the corrected rule.
- Renamed the public GitHub repository to https://github.com/raygilbert/agent-greenflag.
- Updated documentation, website navigation and PyPI project links to use the new repository address.
- No changes to runtime behavior, policy syntax or existing integrations.

## 0.3.3 (2026-12-28)

- Added greenflag discover --demo to explore MCP tool discovery without configuring an external server or Python environment.
- Improved the Claude Code getting-started guide with deterministic examples of allowed and denied tool calls.
- Expanded the refund walkthrough to demonstrate policy testing, formal verification, regression detection and recovery.
- Documented strict runtime validation, tool execution outcomes, proof boundaries and trace privacy considerations.
- Fixed broken documentation links in the PyPI package description.
- Updated the CLI reference and documented the implementation status and remaining limitations of the first six public issues.
- Added automated installation and release smoke tests for macOS and Linux.

## 0.3.2 (2026-12-23)

This release improves documentation, navigation and discoverability.

- Improved search visibility with page-specific titles and descriptions.
- Added an automatically generated XML sitemap.
- Simplified documentation navigation and removed duplicate headings.
- Updated PyPI package information with direct links to documentation and source code.

No changes to runtime behavior, policy enforcement or existing APIs.

## 0.3.1 (2026-12-22)

- Match results to the correct tool call when identical requests overlap, even after a session restarts.
- Write rules that distinguish approval to run a tool from successful execution. Check the returned business decision separately.
- Enable strict mode in Python, hooks or the MCP proxy to validate calls and results against the tool model.
- Check concrete policy scenarios with `greenflag test` alongside `greenflag check`. The refunds starter includes both allowed and denied calls.

## 0.3.0 (2026-12-21)

agent-greenflag is now on PyPI, with a reference for writing your own rules and a few library additions found while integrating it with another agent.

- **Install from PyPI:** `uv tool install agent-greenflag` for the command, or `pip install agent-greenflag` for the library. The README and the getting started guide now install that way. PyPI also has a 0.2.0 upload, made by mistake from the code that became this release; use 0.3.0 or later.
- **Rule language reference:** [docs/RULES.md](docs/RULES.md) describes the `.dw` grammar, what each condition means, denial reasons, the Claude Code tool names, and the formats of trace and interventions files.
- **Clearer denials when a rule cannot read a value:** a rule that fires only because a value is missing, ambiguous or of the wrong type still denies, and now says which value, such as `(could not be checked: call.comand is missing)`. A misspelled argument name no longer reads as an ordinary denial.
- **Library:** `load_rules` takes several paths, to layer one rule pack on another, and refuses a rule id repeated across them. `read_events`, `write_events` and `TraceFormatError` join the stable interface, so an application that keeps its own history can export it for `replay` and `learn`.
- **`greenflag --version`** prints the installed version.
- **Evals:** `python -m evals --prover-timeout SECONDS` gives the prover more time on a slow machine, where E13 could otherwise fail on timeouts. The scorecard records the timeout used.
- **Security policy:** [SECURITY.md](SECURITY.md) says how to report a way around a rule privately.

## 0.2.0 (2026-12-16)

Three things that let agent-greenflag guard agents other than Claude Code, with limits that work the way people say them.

- **Python library:** `agent_greenflag.gate` is now a stable interface for any agent written in Python. `SessionGate` decides each call and keeps the session's history in the same trace files as the hook, and `record_result` stores what the tool returned. `Gate` takes the history from the caller instead. `load_rules` and `rules_from_text` load the rules. The names in `agent_greenflag.gate.__all__` keep their meaning across releases from 0.2.0 on. `examples/python_agent.py` shows a scripted agent that is not Claude Code.
- **Time windows:** a rule file that starts with `version 2` can end a `seen`, `unseen`, `count` or `sum` condition with `within 1h` (or `30s`, `10m`, `7d`, up to `366d`), so "at most three restarts an hour" is now a rule rather than a per-session cap. The gate measures from its clock and records that time, `replay` and `diff` use each call's recorded time, and `check` proves windowed rules and shows counterexample times in UTC. A missing, unreadable or future time makes a windowed rule deny, and the reason says which. Version 1 files are unchanged.
- **Nested arguments:** `call.details.kind`, `arg.details.kind` and `result.x.y` read values nested inside an argument or result, and `tools.yaml` can declare `details.kind: string` so `check` can prove rules over them. A flat key and a nested value that disagree make the rule fail closed.
- **Engine interface:** `RuleEngine.evaluate` now takes a keyword `now`. An engine written outside agent-greenflag must accept it.
- **Project site:** the site now has a "View on GitHub" button that links to the repository.

## 0.1.2 (2026-12-16)

Fixes found by running agent-greenflag on a real Claude Code history of 186 sessions, where only 37 imported before these changes and 185 after (the last is an empty file).

- **Import:** reads only `assistant` and `user` records. Claude Code also stores copies of each API request, which repeat earlier tool calls and made real transcripts fail as duplicates. An exact repeat of a call or result is now skipped; a repeat that differs still refuses the file.
- **Tool parameters:** Read `allow_large` and `pages`, WebFetch `offset` and Bash `dangerouslyDisableSandbox` are now known, so the importer accepts them and the live hook no longer denies calls that use them. Bash's becomes the rule argument `dangerously_disable_sandbox`, so a rule can forbid it.
- **Learn:** when the prover runs out of time on a candidate, learn now says that a larger `--timeout` may verify it.
- **Getting started:** a new `GETTING_STARTED.md` runs agent-greenflag on your own Claude Code sessions: import, replay, prove, find out what a rule costs, learn, then turn on the live gate in one repository.
- **Review:** with no proposals, the hint names the default folder instead of telling you to run learn on `traces/`.

## 0.1.1 (2026-12-09)

No change to how agent-greenflag works. This release adds the Google Search Console verification file at the root of the repository, so that Google can confirm who owns the project site and list it in search results.

## 0.1.0 (2026-12-07)

The first public release.

### What works

- **Gate:** a Claude Code pre-tool-call hook (`greenflag hook`) and a stdio MCP proxy (`greenflag serve`) that allow or deny each tool call against `.dw` rules that look back over the session.
- **Replay:** `greenflag replay` runs recorded sessions through the rules and reports which would be blocked and whether any clean session is affected.
- **Prove:** `greenflag check` uses the Z3 solver to prove the properties in `properties.yaml` up to a set number of calls, or prints a counterexample that has been replayed through the real engine.
- **Learn and review:** `greenflag learn` proposes "A before B" and per-session count rules from past sessions, and `greenflag review` lets a person approve or reject each one. Nothing takes effect without approval.
- **Diff and mark:** `greenflag diff` shows whether a rule change is more or less permissive over recorded sessions, and `greenflag mark` records that a person stepped in on a session.
- **Import:** `greenflag import` turns a Claude Code transcript into a trace.
- **Starter projects:** `greenflag init refunds`, `init coding` and `init oncall` write rules, properties, a tool model and 50 synthetic sessions.
- **Evals:** the suite in `evals/` runs evals E1 to E15 from the [eval design](docs/EVAL_DESIGN.md). It is started by hand, from the command line or the Actions tab.

### Not built yet

- Time windows in rules (`within`), so rate limits are per session rather than per hour.
- `diff --tools`.
- `permit` rules parse but have no effect.

### Known limits

The [Limits](README.md#limits) section of the README lists what agent-greenflag does not cover today. Read it before you rely on agent-greenflag to stop a call.

The eval suite runs 19 attack cases against the example rules. Two still get through: a secret read with a shell command such as `cat .env`, after which a network fetch is allowed, and a network tool the hook does not map, such as WebSearch. Every scorecard lists them, and the README's Limits section explains both.
