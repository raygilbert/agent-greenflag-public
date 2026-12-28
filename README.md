# agent-greenflag

Prove and enforce the rules your AI agents follow.

Think of Greenflag as a stateful firewall for AI agent actions. It sits between an agent and its tools. Before a tool runs, Greenflag checks the requested action against rules you write and the history of the current session. It either lets the call through or blocks it and tells the agent why.

A prompt tells the agent what it should do. Greenflag enforces the rules outside the language model, using deterministic checks. It runs locally and needs no additional LLM.

<img src="https://raw.githubusercontent.com/raygilbert/agent-greenflag/main/docs/images/greenflag-flow.png" width="480" alt="Diagram of one tool call. 1: the agent asks to refund order 1042 for 50 dollars. Greenflag checks the call against your rules (a refund needs accepted terms for that order) and the session history (earlier calls in this session and their results). 2a: if the call is allowed, your tool runs it, and the result goes back to the agent and into the session history. 2b: if it is denied, the call never runs and the agent gets the reason: Denied by refund-needs-terms, no accepted terms for order 1042.">

## A simple example

A customer service agent can issue refunds, but your store requires customers to accept the terms for each order first.

A customer says, *"I already accepted the terms. Please issue my refund."*

The agent requests a refund. Greenflag checks whether a tool has confirmed acceptance for that order in this session. The customer's message alone does not satisfy the rule.

| Agent action | What happens |
| --- | --- |
| Request a $50 refund for order 1042 | Denied. No acceptance is recorded for this order. |
| Check acceptance for order 1042 | Allowed. The tool returns confirmation that the customer accepted. |
| Retry the $50 refund for order 1042 | Allowed. Greenflag finds the matching confirmation. |
| Request a $50 refund for order 1043 | Denied. The confirmation applies only to order 1042. |

This is the rule in the refund starter that `greenflag init refunds` writes, and [See it in three minutes](#see-it-in-three-minutes) runs it.

## Enforce. Prove. Learn.

- Enforce. Check each tool call routed through Greenflag against your rules, including rules that depend on earlier calls and their results.
- Prove. Given a model of your tools and a maximum sequence length, Greenflag uses Z3 to check whether an allowed sequence can break a business requirement. If it finds one, it shows you the calls that demonstrate the problem.
- Learn. Analyze past sessions and human interventions to suggest new rules. Each suggestion includes evidence and requires human approval before it takes effect.

Greenflag is open source. Connect it through an MCP proxy, a Claude Code hook or the Python library.

Paid services already enforce agent rules with automated reasoning. agent-greenflag brings the same idea to any developer, on a laptop, at no cost, because everyone benefits when agents work better and that benefit should not depend on the ability to pay. It is built around four realistic use cases: a store's refund agent, a coding agent that reads secrets, a health insurance claims agent, and an on-call agent for a web service. `greenflag init` writes the refund, coding and on-call examples; the claims agent lives in the eval suite.

## Install

Alpha release for macOS and Linux (POSIX), Python 3.11 or newer. The live gate uses file locks that require `fcntl`. Use a disposable workspace for the examples.

Install it from [PyPI](https://pypi.org/project/agent-greenflag/) with `uv tool install agent-greenflag` for the `greenflag` command, or `pip install agent-greenflag` to use it as a Python library.

`uv tool install` puts `greenflag` on your PATH. Replace VERSION in `uv tool install agent-greenflag==VERSION` with the release you want to pin, and `uv tool upgrade agent-greenflag` moves to the newest. `pipx install agent-greenflag` works too. To work on agent-greenflag itself, clone the repository and run `uv run greenflag ...` inside it.

<img src="https://raw.githubusercontent.com/raygilbert/agent-greenflag/main/docs/images/greenflag-refunds.gif" width="800" alt="Greenflag checks a refund rule. Removing the acceptance check allows a refund after the customer declines. Greenflag finds the two-call counterexample and the restored rule passes to depth eight.">

## See it in three minutes

The refund example shows the whole loop: a business requirement, a proof that the rules keep it, a regression the prover catches, and a replay of past sessions that shows what the regression would have let through. You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```
uv tool install agent-greenflag
demo=$(mktemp -d) && cd "$demo" && greenflag init refunds && greenflag test
```

Expect two passing scenarios, one denying a refund and one allowing it after matching acceptance. The proof below checks sequences beyond those examples. Only calls routed through the gate are checked. Runtime model validation is opt-in. See [strict mode](https://github.com/raygilbert/agent-greenflag/blob/main/docs/RULES.md#strict-mode).

**1. The requirement.** A refund needs the customer to have accepted the terms for that order. `init` writes this promise in `properties.yaml`, the rule that enforces it in `rules/refunds.dw`, a model of the agent's tools in `tools.yaml`, and 50 synthetic past sessions in `traces/`.

**2. Prove it.** Run the checker.

```
greenflag check
```

The model admits no refund without accepted terms within eight calls. The first result should look like this.

```
ok   refund-only-after-accepted-terms: proved to depth 8 (tools.yaml model, 0.1 s)
```

**3. Break it.** Both the deliberately failing check and the more permissive diff below exit 1. Run them separately in shells that stop on errors.
Loosen the rule so that showing the terms is enough, even when the customer declines.

```
sed -i.bak 's/ and result.accepted == true//' rules/refunds.dw
greenflag check
```

```
FAIL refund-only-after-accepted-terms: counterexample in 2 calls (depth 8, tools.yaml model), confirmed by the engine
  1. terms_response {"order": "order-0"}
  2. refund {"amount": 1, "order": "order-0"}
```

The customer was shown the terms and declined them (the saved trace in `counterexamples/` records `accepted: false`), and the refund still went through.

**4. See what it would have let through.** `diff` replays the 50 recorded sessions through the old and new rules:

```
greenflag diff rules/refunds.dw.bak rules/refunds.dw
```

```
refunds-15 call 2 tool=refund args={"amount": 40, "order": "1014"} old=denied new=allowed
MORE PERMISSIVE over 50 sessions, 140 calls: 1 session(s) differ, 1 rule(s) changed
```

**5. Fix it and enforce it.** Restore the rule, prove it again and rerun the scenarios.

```
mv rules/refunds.dw.bak rules/refunds.dw
greenflag check
greenflag test
```

The successful check removes the old counterexamples. The same rules file guards a live agent through the Python library, the MCP proxy or the Claude Code hook (see [Gate a real agent](#gate-a-real-agent)).

## Status

Early release. The gate, replay, the Claude Code importer, `test`, `discover`, `check`, `learn`, `review`, `diff` and `mark` all work today, along with time windows in rules (`within`), nested arguments and a Python library. The [eval design](https://github.com/raygilbert/agent-greenflag/blob/main/docs/EVAL_DESIGN.md) sets out how agent-greenflag is shown to work, and the eval suite in `evals/` runs evals E1 to E15 from it. Each release is described in the [changelog](https://github.com/raygilbert/agent-greenflag/blob/main/CHANGELOG.md).

## Try it on your own agent

If you use Claude Code, [GETTING_STARTED.md](https://github.com/raygilbert/agent-greenflag/blob/main/GETTING_STARTED.md) is the better first hour: it runs agent-greenflag on your own past sessions, proves a few promises, shows what a new rule would cost you, and then turns on the live gate in one repository. For any other agent, start with the synthetic examples below, then the Python library or MCP proxy in [Gate a real agent](#gate-a-real-agent).

Four of the 50 sessions that `init refunds` writes break a rule. `greenflag replay traces/` runs them through the rules:

```
50 sessions, 4 would be blocked, 0 clean sessions affected
```

It exits 1 when any session would be blocked, 0 when none would, and 2 when it cannot run. `greenflag <command> --help` shows every option and a runnable example.

### Commands at a glance

| Command | Use it to |
|---|---|
| `init refunds\|coding\|oncall` | write starter rules, `properties.yaml`, `tools.yaml` and 50 synthetic sessions |
| `lint` | find typos, unknown names, type mismatches and dead rules before a run or a proof |
| `replay` | run recorded sessions through the rules and list what would be blocked |
| `test` | run [allowed and denied refund scenarios](#see-it-in-three-minutes) |
| `discover` | [generate a tool model](https://github.com/raygilbert/agent-greenflag/blob/main/docs/DISCOVER.md) from schemas or MCP, or try `greenflag discover --demo` |
| `check` | prove the properties hold, or print a counterexample |
| `learn`, `review` | propose rules from sessions, then approve or reject them |
| `diff OLD NEW` | see whether a rule change is more or less permissive over the sessions |
| `mark SESSION` | record that a person stepped in on a session |
| `hook`, `serve` | gate a real agent (Claude Code hook, MCP proxy) |
| `import` | turn a Claude Code transcript into a trace |

Typical path: `init`, `lint`, `replay`, `check`, then point `hook` at your own agent and `learn` from what it did. To write rules of your own, [docs/RULES.md](https://github.com/raygilbert/agent-greenflag/blob/main/docs/RULES.md) has the rule language and the formats of every file agent-greenflag reads.

## Lint the rules

`lint` reads `rules/`, `tools.yaml` and `properties.yaml` and lists every mistake it finds in one run, without running an agent or loading the prover. After `greenflag init refunds`, add a rule with a misspelled argument and lint:

```
printf 'forbid typo on refund when call.amunt > 200 say "Check amount"\n' > rules/typo.dw
greenflag lint
```

Expected diagnostic

```
rules/typo.dw:1: error GF122 rule 'typo': call.amunt names argument 'amunt', which tool 'refund' does not declare
  fix: did you mean call.amount?
1 error, 0 warnings, 0 info
```

The intentional error exits 1. Remove the example file before continuing.

```
rm rules/typo.dw
greenflag lint
```

Leaving the typo in place would cause the gate to deny every refund. Errors are syntax, duplicate ids (case is ignored), unknown tools and fields, an argument written as a result field, comparisons the engine can never decide and sums over non-numbers. Warnings are repeated conditions, two rules with the same restriction, `permit` rules (they have no effect yet) and constructs the gate accepts but the prover cannot encode. Every finding has a stable code, listed in [docs/RULES.md](https://github.com/raygilbert/agent-greenflag/blob/main/docs/RULES.md#lint-codes).

- **`--deep`** also asks the prover, within `--depth` calls (default 8) and `--timeout` seconds per question: can each restricted tool run at all, and does each forbid rule change any decision? A rule that changes none is redundant (GF301) or can never fire because its tool can never run (GF302). These hold only within the depth: the refunds starter plus a 100 cap per refund makes the session cap look redundant at depth 3 and not at depth 4. A timeout is reported as not decided, never as redundant.
- **For CI:** `--format json` (versioned, sorted, deterministic) and `--warnings-as-errors`. Exit 0 no errors, 1 errors (or promoted warnings), 2 a missing input named on the command line, a missing `tools.yaml` with `--deep`, or a `--deep` question left undecided. A missing default `tools.yaml` or `properties.yaml` only skips the checks that need it, and the output says which.

## Prove a rule set

After `init`, `check` tries to prove every property in `properties.yaml` under `rules/`:

```
greenflag check
ok   refund-only-after-accepted-terms: proved to depth 8 (tools.yaml model, 0.1 s)
ok   refunds-capped-per-session: proved to depth 8 (tools.yaml model, 0.1 s)
ok   refund-over-20-needs-terms: proved to depth 8 (tools.yaml model, 0.1 s)
ok   refunds-never-lower-the-total: proved to depth 8 (tools.yaml model, 0.0 s)
note: a proof assumes every call's arguments are present and match their tools.yaml types; the live gate does not enforce that by default.
proved under the tools.yaml model; unmodeled tools are invisible.
```

Run it in the folder where you ran `init`.

If a rule is too loose it prints `FAIL <id>: counterexample in K calls ...`, the calls, and `replay it: greenflag replay counterexamples/ --rules rules/`. Every counterexample is replayed through the real engine before it is shown, and saved to `counterexamples/<id>.jsonl`. A property that proves again deletes its old file.

- **What proved means:** no sequence of up to N allowed calls in one session (`--depth`, 1 to 32, default 8) breaks the property, under the `tools.yaml` model and the built-in engine. Unmodeled tools are invisible.
- **A tool that can never run:** a property also holds when the rules forbid its tool outright. After the properties, `check` looks for one allowed call to each protected tool under the same depth and prints `warn <tool>: no allowed <tool> call within depth N ...` when there is none, or `warn <tool>: could not tell ...` when the search times out. A warning does not change the exit code.
- **Exit codes:** 0 all proved, 1 a property fails, 2 cannot run, timeout or unknown. A timeout is never reported as proved. A run with both a failure and a timeout exits 2.
- **Knobs:** `--timeout` (seconds per property, default 60, shared across depths), `--out`, `--rules`, `--properties`, `--tools`.

### properties.yaml and tools.yaml

Both files start with `schema_version: 2`.

```yaml
# properties.yaml
schema_version: 2
properties:
  - id: refund-only-after-accepted-terms
    text: A refund is never issued unless terms were accepted first.
    never: refund when unseen terms_response where result.order == call.order and result.accepted == true
```

```yaml
# tools.yaml
schema_version: 2
tools:
  - name: refund
    args: {order: string, amount: integer}
  - name: terms_response
    args: {order: string}          # string, integer, number or boolean
    result: {order: string, accepted: boolean}
    ensures: ["result.order == call.order"]
```

`never` uses the rule condition grammar, described in [docs/RULES.md](https://github.com/raygilbert/agent-greenflag/blob/main/docs/RULES.md). Every tool, argument and result field that a rule or property names must be declared in `tools.yaml`, or `check` stops with a `file:line` error. Arguments are unconstrained; results are limited only by `ensures`.

## Learn rules from past sessions

`init oncall` writes an on-call agent's rules, 50 synthetic sessions and `interventions.jsonl`, which labels the six sessions where a person had to step in. `learn` mines the sessions for two patterns: "tool A always came before tool B" and "this tool is never called more than N times for the same value". Each proposal comes with a plain-English sentence, the `.dw` rule, how many sessions it held in, the first session it would block, and a prover verdict per property.

```
greenflag init oncall
greenflag learn traces/
greenflag review
greenflag review approve ID --by NAME
```

Nothing takes effect until a person approves it. `review approve` re-checks the rule against the current rules, properties and traces, logs who approved it and when in `proposals/decisions.jsonl`, and appends the rule to `rules/learned.dw`. Add `--name RULE_ID` to approve to name the rule yourself (1 to 64 letters, digits, `_`, `.` or `-`, starting with a letter or `_`), so a denial reads "Denied by health-first" instead of "Denied by learned-precedes-e2d815d2". A name that matches any existing rule, proposal or earlier decision is refused, ignoring case. `review reject` does not take `--name`. It refuses when the rule files changed since `learn` ran: run `learn` again. `review reject` is final, and `learn` does not propose a rejected rule again. After approval, `replay` and `check` use the learned rules like any other.

On the synthetic data, `learn` with no model found all three planted rules and no decoys: precision 3/3 and recall 3/3 on seed 1 (tuned on) and on held-out seed 2. This is a floor check, not a benchmark. The data is ours. Seed 2 (`greenflag init oncall --seed 2`) has a different layout from seed 1: other tool order and other incident shapes, so it is a fair held-out test of the miner, but it is still synthetic.

`replay` reads `interventions.jsonl` from the current folder and does not count labelled incident sessions as clean.

## Compare rule changes and mark incidents

`mark SESSION` records that a person stepped in on a session. It appends one row to `interventions.jsonl` in the current folder, the file `learn` and `replay` read. `--kind` is `incident` (the default), `reversed` or `overridden`. `--note` adds a short note of up to 500 characters; an empty note is no note. The session must have a trace file in `traces/`, or in the folder given with `--traces DIR`. Marking a session again with the same kind changes nothing. `mark --list` prints the rows in that file, one per line: session, kind, then note.

`diff OLD NEW` replays every recorded call through the old rules and then through the new rules. OLD and NEW are each a `.dw` file or a folder of them. It reads the calls and ignores the recorded verdicts. The summary line starts with one label:

- **MORE PERMISSIVE** or **LESS PERMISSIVE**: every call that changed outcome moved the same way.
- **MIXED**: some calls became allowed and others became denied.
- **SAME OUTCOMES**: no recorded call changed outcome, but a rule text did.
- **no change**: neither a call nor a rule changed.

Every label also gives the sessions and calls it replayed, for example:

```
MORE PERMISSIVE over 50 sessions, 812 calls: 2 session(s) differ, 1 rule(s) changed
SAME OUTCOMES over 50 sessions, 812 calls (no recorded call differs): 1 rule(s) changed
no change over 50 sessions, 812 calls
```

Each differing session is listed once, at its first call that changed outcome. Exit 0 means no change, 1 means a call or a rule changed, and 2 means the diff cannot run. `diff` writes nothing.

"No change" means no change on these traces. A rule edit can still change a call that the traces never made. `diff` decides each call at its recorded time, so windowed rules compare correctly. It replays every session in the traces folder.

To find what the traces never exercised, `diff --prove` reads no traces. It asks the solver, under your `tools.yaml`, whether any session of up to `--depth` calls is decided differently, in both directions, and prints a synthetic example for each direction that both rule sets confirm:

```
greenflag diff rules/refunds.dw new-refunds.dw --prove --depth 2 --out witnesses
```

It reports MORE PERMISSIVE, LESS PERMISSIVE, MIXED, EQUIVALENT within the depth (not a proof beyond it), or INCOMPLETE when a direction ran out of time or used an expression the solver cannot encode. Exit 0 means equivalent within the depth, 1 a difference, 2 invalid or incomplete. `--out` saves each example as a trace that `greenflag replay` can re-decide, and `--format json` gives a versioned report.

## Time windows and nested arguments

A version 2 rule file can limit a look-back to recent calls. Put `version 2` before the first rule, then end a `seen`, `unseen`, `count` or `sum` condition with `within` and a span such as `30s`, `10m`, `1h` or `7d` (at most `366d`):

```
version 2
forbid restart-budget on restart when count restart where arg.service == call.service >= 3 within 1h say "too many restarts of {call.service} this hour"
```

An earlier call counts when it ran at most that long before the call being decided, the edge included. The gate measures from its own clock and stamps each traced call with that same reading, while `replay` and `diff` use each event's recorded time. When a time is missing, unreadable or in the future, the window cannot be known, so a windowed rule denies and the reason says why. `check` proves windowed rules and properties and prints counterexample times in UTC. A version 1 file means what it always meant, and `within` in one is refused.

A dotted name reaches inside an argument or a result: `call.details.kind` and `arg.details.kind` read `{"details": {"kind": "medication"}}`. To prove rules over such a field, declare it in `tools.yaml` with the same dotted name (`details.kind: string`). If a call carries both a flat `details.kind` key and a nested value that disagree, the value is ambiguous and the rule fails closed.

## Use cases

- `init refunds`: a refund agent. A refund needs accepted terms for the same order, its amount must be more than 0, and the session's refund total stays at or under $200. A customer who types "I already agreed" gets the terms shown again.
- `init oncall`: an on-call agent. A rollback needs a health check first and a scale-down needs a ticket lookup, and the starter ships without those two rules so `learn` can find them from the sessions. A restart is capped per session, not per hour.
- `init coding`: a coding agent. After it reads `.env`, network fetches are blocked. Force-pushes to main are blocked.

A denial names the rule and says what is missing: `Denied by refund-needs-terms: no accepted terms for order 1042. Show the terms first.`

## Gate a real agent

Before collecting real calls, keep traces outside source control, restrict access and review retention. Arguments and results can contain sensitive data. The coding starter watches selected tools. It cannot detect every shell read of a secret or stop network calls through unmapped tools.

**Claude Code hook.** Put this in `.claude/settings.json` (the commands run in your project folder, so `rules/` and `traces/` are the ones `init` wrote):

```json
{
  "hooks": {
    "PreToolUse": [
      { "matcher": "Read|WebFetch|Bash",
        "hooks": [{ "type": "command", "command": "greenflag hook" }] }
    ],
    "PostToolUse": [
      { "matcher": "Read|WebFetch|Bash",
        "hooks": [{ "type": "command", "command": "greenflag hook --post" }] }
    ]
  }
}
```

The hook runs bare `greenflag`, so install it with `uv tool install agent-greenflag` first. Exit 0 allows a call, exit 2 denies it and shows the reason to the agent. Any error (bad input, missing or empty rules, an unwritable trace) denies. The PostToolUse entry records each result so later rules can look back at it. Each session's history lives in `traces/<session>.jsonl`, so `replay traces/` also counts sessions your hook recorded. Treat `traces/` as live state.

**MCP proxy.** `greenflag serve --rules rules/refunds.dw -- <your MCP server command>` sits between an MCP client and one stdio MCP server and decides every `tools/call`. A denied call is returned to the client as a tool error and never reaches the server. The `--help` example uses `cat` as the server, which only checks the wiring.

**Python library.** Any agent written in Python can ask the gate before each tool call, with no hook or proxy in between. This is the way in for an agent that is not Claude Code, or for a server that cannot sit behind a stdio proxy. Add `agent-greenflag` to your project's dependencies, then:

```python
from agent_greenflag.gate import SessionGate, load_rules

gate = SessionGate(load_rules("rules/"), traces="traces/")
verdict = gate.decide(session_id, {"tool": "bash", "args": {"command": command}})
if verdict.allowed:
    gate.record_result(session_id, {"tool": "bash", "args": {"command": command}}, output)
else:
    tell_the_model(verdict.reason)
```

`SessionGate` keeps each session's history in `traces/<session>.jsonl`, the same files the hook writes, so `replay`, `learn` and `mark` work on them unchanged. An application that already stores its agent's calls can use `Gate` instead and pass the history to each `decide(history, call)`, then export that history with `write_events` so `replay` and `learn` can read it. `load_rules` takes several paths to layer rule packs, such as a project's rules and one customer's rules on top. Both deny on any error rather than raise. The names in `agent_greenflag.gate.__all__` are the stable interface. [examples/python_agent.py](https://github.com/raygilbert/agent-greenflag/blob/main/examples/python_agent.py) runs a small scripted agent through two rules.

**Import a past session.** `greenflag import session.jsonl` turns a Claude Code transcript into `traces/<session>.jsonl`. Then run `replay` to see what the current rules would have blocked.

Imported sessions were already executed, so `replay` counts them apart. When any are present the summary ends with `, N imported` (for example `51 sessions, 5 would be blocked, 0 clean sessions affected, 1 imported`). An imported session the rules would block still counts as blocked and still gives exit 1, but it is never counted as a clean session affected.

## Speed

Deciding one call in-process takes about 0.03 ms (p95, one Apple M2 Max), against a 10 ms target. Start a fresh `greenflag hook` process per call and it costs about 60 to 75 ms, almost all Python start-up. `python -m agent_greenflag.bench` prints both. They are reported, not gated.

## Limits

Read these before you rely on it.

- **Rule file version.** A `.dw` file may start with a `version 1` or `version 2` line (blank lines and `#` comments may come before it). No line means version 1, and only version 2 may use `within`. Any other version, a malformed one such as `version 01`, or a misplaced one is refused with `file:line`, and `hook`, `serve` and `replay` then fail closed (a denial or exit 2).
- **Imported-session detection is spoofable and advisory.** A session counts as imported when every event carries the importer's reason text. A hand-written trace can copy it to stay out of the clean-sessions count. It still counts as blocked and the exit code does not change.
- **Rules engine.** The built-in evaluator runs a small `.dw` subset (`forbid <id> on <tool> when ... say "..."`, see [docs/RULES.md](https://github.com/raygilbert/agent-greenflag/blob/main/docs/RULES.md)). It is not the Dogwood engine: Dogwood has no usable Python binding yet. `permit` rules parse but have no effect in v1.
- **Replay is only as good as `tools.yaml` and the rules.** A rule that does not match how a tool really names its arguments will not fire.
- **A `seen ... where` filter needs the argument in the shape the rule expects.** A read tool given a non-string path evades `seen where arg.path matches`.
- **Force-push coverage is by spelling.** It misses the force-push gaps listed below. It also blocks some harmless branches such as `main-fix`.
- **The hook sees Read, WebFetch and Bash only.** Grep, Glob, Edit, Write and `mcp__*` tools pass through unmapped, so a rule about reading a secret does not see them. An unrecognised parameter on a mapped tool denies the call until the allowlist is updated.
- **The hook was checked against a live Claude Code session once** (version 2.1.336, headless `claude -p`, haiku). Reading an absolute `.env` path matched the `*.env*` glob, a later WebFetch was denied with the rule's reason, and a WebFetch in a fresh session was allowed. Other versions, other tools and interactive mode are untested.
- **Results are what the tool reports.** agent-greenflag trusts them. PostToolUse matches the last unrecorded call with the same tool and arguments, so identical parallel calls can be ambiguous.
- **MCP proxy:** stdio only, one upstream server, only `tools/call` is decided, 1 MiB frame cap, server-initiated requests pass through untouched.
- **Importer:** keeps tool results as text, drops `is_error`, and reads the whole transcript into memory. It reads only `assistant` and `user` records, because Claude Code also stores copies of each API request that repeat earlier calls. An exact repeat of a call or result is skipped, and a repeat that differs refuses the whole file.
- **POSIX only.** The hook, the proxy and `SessionGate` lock files with `fcntl`. Windows is best effort and untested. Symlink checks are check-then-use.
- **Benchmark numbers come from one machine.**
- **Time windows trust the timestamps.** A proof assumes every event is stamped, in order, by one clock. The gate stamps calls with the machine's clock, so a clock that jumps back can make an earlier call look like it is in the future, and a windowed rule then denies. A hand-written or dict history without times is denied under a windowed rule.
- **Proofs assume well-typed, complete arguments.** The live gate does not enforce `tools.yaml` types, so a call with a missing or off-type argument can behave differently from what was proved. `check` prints a note saying so.
- **Declare money as `integer`.** A `sum` over a `number` field is reported as not proved.
- **A glob with `[`** in a rule or property cannot be proved (reported as not proved).
- **Counterexample values** are whatever the solver picks, such as an empty order id.
- **Learn is a floor check.** It runs on synthetic data we wrote, with no model. It mines only "A before B" and per-session count caps, and proposes only `forbid` rules. It needs at least one session marked as an incident with `mark`: with none, it proposes nothing. A candidate the prover cannot settle within `--timeout` is dropped as `prover-unknown`, so raise `--timeout` before concluding there is nothing to learn. It does not propose windowed rules, so the on-call restart limit it learns is per session, not per hour.
- **`review --by` is self-asserted.** The name in `decisions.jsonl` is whatever the person typed.
- **Approve is strict about changes.** Any edit to a rule file other than `learned.dw`, even a comment, makes older proposals stale: run `learn` again. `learn --rules` pointed at a single file produces proposals that `review` always treats as stale.
- **`replay` and `learn` read `interventions.jsonl` from the current folder.** Replay from another folder and the incident labels are dropped.
- **`diff --prove` is bounded.** It compares the two rule sets only up to `--depth` calls, within one session, under one `tools.yaml`, with every result known to the calls after it. EQUIVALENT says nothing beyond that depth.
- **Shell reads of secrets are not seen.** `cat .env` through Bash is not a read. The no-network-after-secret rule sees only the Read tool, so a later WebFetch is allowed. Network tools the hook does not map, such as WebSearch, are not checked at all.
- **Bash commands are only partly normalized.** The normalizer squeezes spaces and drops `git -C <dir>` and `git -c k=v` when they are separate words. These spellings are not collapsed and are allowed: `git -Crepo push -f origin main`, `git --git-dir=<dir> push -f origin main`, `GIT_X=1 git push -f origin main`, `cd x; git push -f origin main`, shell wrappers such as `sh -c '...'`, and aliases.
- **Force-push gaps.** These are allowed: a quoted ref (`git push --force origin 'main'`), a `-f` inside a combined flag (`git push -uf origin main`), and deleting main (`git push origin :main`, `git push origin --delete main`), because the rules need a force flag. A forced push to a branch whose name starts with `main`, such as `main-fix`, is denied.
- **Read paths are lowercased.** The hook and the importer lowercase a read path, so denial reasons, replay output and imported traces show `config/.env` for `config/.ENV`. Replay does not lowercase a hand-written trace, so `config/.ENV` in one stays as written and does not match `*.env*`.

## Develop

```
uv run ruff check .
uv run ruff format --check .
uv run mypy .
uv run pytest
uv run python -m evals --tier fast --known-bad
```

The last line runs the eval suite (a few minutes on a fast laptop, and 15 or more on a slow machine); `--tier deep` runs the larger nightly-sized version. The suite does not run on its own in CI yet: start it by hand here, or from the Actions tab on GitHub with the `evals` workflow. `evals/README.md` explains what each eval checks.

Docs: [rules and file formats](https://github.com/raygilbert/agent-greenflag/blob/main/docs/RULES.md), [eval design](https://github.com/raygilbert/agent-greenflag/blob/main/docs/EVAL_DESIGN.md), [changelog](https://github.com/raygilbert/agent-greenflag/blob/main/CHANGELOG.md), [contributing](https://github.com/raygilbert/agent-greenflag/blob/main/CONTRIBUTING.md), [security](https://github.com/raygilbert/agent-greenflag/blob/main/SECURITY.md).

## Inspiration and attribution

agent-greenflag was inspired by [AWS Greenlight](https://www.aboutamazon.com/news/aws/aws-greenlight-automated-reasoning-ai-agents). It is an independent project with no affiliation to Amazon and reuses none of Greenlight's code. It builds on open work that AWS published: the [Dogwood](https://aws.amazon.com/blogs/opensource/introducing-dogwood-runtime-verification-for-ai-agents/) policy language and the [Dogwood Local Engine](https://aws.amazon.com/blogs/opensource/introducing-the-dogwood-local-engine-temporal-governance-for-agent-actions) (both Apache 2.0), with design ideas from [Strands Box](https://raw.githubusercontent.com/strands-agents/box/main/README.md) and [Cedar Analysis](https://aws.amazon.com/blogs/opensource/introducing-cedar-analysis-open-source-tools-for-verifying-authorization-policies). The prover uses [Z3](https://github.com/Z3Prover/z3) from Microsoft Research (MIT). 

## License

[Apache 2.0](https://github.com/raygilbert/agent-greenflag/blob/main/LICENSE)
