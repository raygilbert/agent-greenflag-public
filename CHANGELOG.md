# Changelog

Each release of agent-greenflag is listed here, newest first. The version in `pyproject.toml` matches the release tag.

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
