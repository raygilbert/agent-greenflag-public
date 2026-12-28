# Rules and file formats

This is the reference for writing your own rules and for reading or writing the files agent-greenflag keeps. The [README](../README.md) shows the commands; this page says exactly what each file may hold.

## Rule files (`.dw`)

A rule file holds one rule per line. Blank lines and lines that start with `#` are skipped. `hook`, `serve`, `replay`, `check` and the Python library all load either one `.dw` file or every `.dw` file in a folder, and two rules with the same id (ignoring case) are refused. The library's `load_rules` also takes several paths, to layer one pack on another.

```
version 2
forbid refund-needs-terms on refund when unseen terms_response where result.order == call.order and result.accepted == true say "no accepted terms for order {call.order}. Show the terms first."
```

### Strict mode

`greenflag check` reasons about the modeled tools, typed arguments and declared result guarantees up to the selected call depth. The default runtime evaluates the rules without requiring every tool to match the model. Both modes apply only to routed calls. Use `--strict tools.yaml` on `serve` or on both hook commands with a model matching that integration. A proof still depends on the accuracy of the model. Start a fresh session when switching models. Compare `greenflag check --identity` with the policy and model identity on the decision. Strict mode rejects unknown tools and missing or mistyped arguments. Invalid results cannot authorize later calls. Validation after execution cannot undo an external action.

Install the Python library in the active environment and run this from a fresh `greenflag init refunds` workspace. Here the order should be a string.

```python
from agent_greenflag.gate import SessionGate, load_rules
from agent_greenflag.prove.strict import load_strict

call = {"tool": "terms_response", "args": {"order": 123}}
default = SessionGate(load_rules("rules"), "default-traces")
strict = SessionGate(load_strict("rules", "tools.yaml"), "strict-traces")
assert default.decide("demo", call).allowed
assert not strict.decide("demo", call).allowed
```

### Permission, completion and approval

Permission to start a lookup says nothing about its result. A completed call may have failed. A successful lookup can still return a business denial. These example rules show progressively stronger prerequisites for the same service.

```
forbid wait on proceed when unseen lookup where arg.service == call.service and outcome.completed == true say "Wait for the lookup."
forbid retry on scale when unseen lookup where arg.service == call.service and outcome.status == "succeeded" say "Require a successful lookup."
forbid approval on deploy when unseen lookup where arg.service == call.service and outcome.status == "succeeded" and result.approved == true say "Require approval."
```

Record the execution status separately from the returned decision. A missing callback remains pending. An older result without a status does not establish success. The solver does not model outcome predicates. Test these rules through the runtime and replay. See [the executable example](../tests/test_outcomes.py).

### Checking legitimate workflows

`greenflag check` warns when a protected tool has no allowed call within the bound. This is advisory, including when a tool was intentionally disabled. An inconclusive search produces a separate warning. For a required workflow, run `greenflag test` and require exit 0. The refunds starter expects a $50 refund after acceptance. A $1 cap still permits some refunds but fails that scenario.

### Grammar

```
file        := [version] rule*
version     := "version" digits            ("1" or "2"; no leading zero)
rule        := effect rule_id "on" tool ["when" condition ("and" condition)*] ["say" string]
effect      := "forbid" | "permit"         (permit parses but has no effect yet)
condition   := "seen" tool [where] [within]
             | "unseen" tool [where] [within]
             | "count" tool [where] comparison integer [within]
             | "sum" tool "." field [where] ["+" "call." name] comparison number [within]
             | "call." name operator value
where       := "where" test ("and" test)*
test        := ("arg." name | "result." name) operator value
operator    := comparison | "matches" | "not" "matches"
comparison  := "==" | "!=" | "<" | "<=" | ">" | ">="
value       := "call." name | string | number | "true" | "false"
within      := "within" digits unit        (no space: 30s, 10m, 1h, 7d; at most 366d)
```

Names are letters, digits, `_`, `.` and `-`. Strings are double-quoted and have no escapes. There is no `or`: write two rules instead, which is why the coding starter has one rule per spelling of a force push.

### What a rule means

- **Default allow.** A call is allowed unless a `forbid` rule fires. A forbid fires when its tool is the call's tool and none of its conditions is false. A forbid with no `when` fires on every call to its tool.
- **`call.<name>`** is an argument of the call being decided. **`arg.<name>`** and **`result.<name>`** are an argument and a result field of an earlier call in the same session.
- **`seen` and `unseen`** ask whether some earlier call to that tool passes every test in its `where`. **`count`** counts those calls. **`sum`** adds up one argument over them, plus the current call's argument when you write `+ call.<name>`.
- **Only calls that ran count.** Look-backs range over earlier calls that were allowed. A denied call never ran.
- **`matches`** takes a glob (`*` and `?`), case-sensitive. `not matches` is its negation.
- **Nested names.** `call.details.kind` reads `{"details": {"kind": "medication"}}`. If a flat key `details.kind` also exists and disagrees, the value is ambiguous.
- **Fail closed.** A condition that cannot be compared (a missing argument, a wrong type, `matches` on a non-string, a non-numeric amount in `sum`) is neither true nor false, and the rule still fires. A misspelled argument name therefore denies every call to that tool, and the reason ends with what could not be checked, such as `(could not be checked: call.comand is missing)`. Run `greenflag lint` (it names the misspelling and suggests the declared name) and `replay` before you turn a new rule on. In a `where` clause the same problem only means that earlier call does not match.
- **Time windows** need `version 2` at the top of the file. `within 1h` keeps earlier calls at most one hour before the call being decided, edge included. If a needed time is missing, unreadable or in the future, the rule denies and says why.

### Lint codes

`greenflag lint` reports each finding with one of these codes. A code keeps its meaning across releases. Errors exit 1, warnings exit 0 unless `--warnings-as-errors`, info never changes the exit code.

| Code | Severity | Meaning |
|---|---|---|
| GF101 | error | a rule line does not parse, including the `version` line (a bad `version` line stops that file, since every later line depends on it) |
| GF102 | error | a rule file cannot be read: a symlink, not a regular file, over 1 MB, or not UTF-8 |
| GF103 | error | the rules path holds no rules |
| GF104 | error | a rule id is used twice across all rule files, compared without case |
| GF111 | error | `tools.yaml` does not load (the reference checks are then skipped) |
| GF112 | error | `properties.yaml` does not load |
| GF121 | error | a clause names a tool `tools.yaml` does not declare |
| GF122 | error | a clause names an argument or result field its tool does not declare |
| GF123 | error | an argument written as `result.<name>`, or a result field as `arg.<name>` or `call.<name>` |
| GF124 | error | a comparison the engine can never decide, given the declared types |
| GF125 | error | `sum` over a field that is not a number |
| GF126 | error | a call argument used as a `matches` pattern (`check` refuses it) |
| GF201 | warning | the same condition, or the same `where` test, twice in one clause |
| GF202 | warning | two rules with different ids restrict the same tool under the same conditions |
| GF203 | warning | a `permit` rule: it parses but has no effect yet |
| GF204 | warning | the gate enforces it but the prover cannot encode it: a `[` or backslash in a pattern, a backslash or a character above U+2FFFF in a string, a sum over a `number` field |
| GF301 | warning | `--deep`: removing this forbid rule changes no decision within the depth |
| GF302 | warning | `--deep`: this forbid rule's tool has no allowed call within the depth even without it, so it never fires |
| GF303 | info | `--deep`: a restricted tool has no allowed call within the depth |

### Denial reasons

`say` gives the reason the agent sees: `Denied by <rule-id>: <your text>`. In the text, `{call.<name>}` is an argument of the call being decided and `{seen.<name>}` is an argument of the earliest earlier call that satisfied the rule's first `seen` condition. A missing value shows as `?`. Values are cleaned of control characters and cut to 120 characters. A rule without `say` gives `denied by rule <id>`.

Write the reason as what to do instead ("Show the terms first."), because the agent reads it and can change course.

### Claude Code tool names

The hook and the importer turn Claude Code tools into these rule tools and arguments. Any other parameter is refused, so the call is denied until the table is updated.

| Claude Code | Rule tool | Arguments |
|---|---|---|
| Read | `read` | `path`, `offset`, `limit`, `pages`, `allow_large` |
| WebFetch | `web_fetch` | `url`, `prompt`, `offset` |
| Bash | `bash` | `command`, `timeout`, `run_in_background`, `description`, `dangerously_disable_sandbox` |

Other Claude Code tools pass through unchecked. A read path is lowercased.

## Traces (`traces/<session>.jsonl`)

One file per session, one JSON object per line, in the order things happened. The hook, the MCP proxy, `SessionGate` and the importer write them, and `replay`, `learn`, `diff` and `mark` read them. The session id is 1 to 64 letters, digits, `_` or `-`, and it is also the file name. New trace files and folders are readable by their owner only.

A trace has two kinds of line. A decision line is written when a call is decided. A result line is appended when that call's tool returns, so a slow result sits after any decisions made while it was pending:

```json
{"schema_version": 2, "kind": "decision", "session": "refunds-01", "seq": 0, "ts": "2026-01-05T09:00:00Z", "tool": "terms_response", "args": {"order": "1000"}, "result": null, "verdict": {"allowed": true, "reason": "allowed"}, "rule_ids": []}
{"schema_version": 2, "kind": "decision", "session": "refunds-01", "seq": 1, "ts": "2026-01-05T09:00:01Z", "tool": "refund", "args": {"order": "1000", "amount": 20}, "result": null, "verdict": {"allowed": false, "reason": "Denied by refund-needs-terms: ..."}, "rule_ids": ["refund-needs-terms"]}
{"schema_version": 2, "kind": "result", "session": "refunds-01", "seq": 0, "ts": "2026-01-05T09:00:02Z", "result": {"order": "1000", "accepted": true}}
```

Decision line:

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | integer | `2` |
| `kind` | string | `"decision"` |
| `session` | string | The session id |
| `seq` | integer | Position in the session, from 0 |
| `ts` | string | When the call was decided, ISO 8601 with a zone (UTC from the gate) |
| `tool`, `args` | string, object | The call, with the rule tool and argument names |
| `result` | any JSON | `null` when the result comes on a result line. A result here has no known arrival time (see below). Must be present |
| `verdict` | object | `allowed` (boolean) and `reason` (string) |
| `rule_ids` | list of strings | The rules that denied it, empty when allowed |

Result line:

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | integer | `2` |
| `kind` | string | `"result"` |
| `session` | string | The session id |
| `seq` | integer | The `seq` of the decision this result answers. Each decision gets at most one result |
| `ts` | string | When the result was recorded |
| `result` | any JSON | What the tool returned |

Replay, `diff` and `learn` decide each call with only the results whose lines come before it, so they reach the verdicts the gate reached live. Line order decides this, not `ts`, so equal timestamps are fine.

Version 1 traces (`"schema_version": 1`, no `kind`, the result on the decision line) are still read. They do not say when a result arrived, so it counts for every later decision in the session. A replay of a version 1 trace can therefore allow a call that the gate denied live while its earlier call's result was still pending.

From Python, `agent_greenflag.gate.read_events` and `write_events` read and write this format, so an application that keeps its own history, as `Gate` callers do, can export it and then run `replay` and `learn` on it. Each `Event` carries `result_at`, the number of decisions made before its result arrived (`None` when not known), and `write_events` places result lines from it.

## Interventions (`interventions.jsonl`)

One file at the root of the workspace, the folder you run commands in. `mark` appends to it, and `learn` and `replay` read it. Each line marks one session where a person stepped in:

```json
{"schema_version": 1, "session": "oncall-07", "kind": "incident", "note": "rolled back without a health check"}
```

`kind` is `incident`, `reversed` or `overridden`. `note` is optional, up to 500 characters, with no control characters. The file is capped at 1 MB, a symlink is refused, and any bad line fails the whole read with its line number.

## Proving: `properties.yaml` and `tools.yaml`

Both start with `schema_version: 2`. A property's `never:` takes a rule's condition list (the part after `on`), and every tool, argument and result field that a rule or property names must be declared in `tools.yaml`. The [README](../README.md#propertiesyaml-and-toolsyaml) has an example of each.

## Policy tests (`policy-tests/*.yaml`)

`greenflag test` turns a requirement into a regression test: given these earlier calls, this call must be allowed or denied. It runs the real rule engine with no agent, tool or solver, writes nothing, and never reads the clock. A passing scenario shows how the rules treat that one scenario, not that they hold for every session; `greenflag check` is the proof.

```yaml
schema_version: 1
tests:
  - name: Refund without terms
    history: []
    call: {tool: refund, args: {order: "1042", amount: 50}}
    expect: {decision: deny, rule: refund-needs-terms}
  - name: Refund with matching acceptance
    history:
      - tool: terms_response
        args: {order: "1042"}
        result: {order: "1042", accepted: true}
    call: {tool: refund, args: {order: "1042", amount: 50}}
    expect: {decision: allow}
```

`greenflag init refunds` writes this file as `policy-tests/refunds.yaml`, so this runs as written:

```sh
greenflag init refunds
greenflag test policy-tests/ --rules rules/
```

- **Keys:** a scenario has `name`, `history` (optional, default empty), `call` and `expect`. A history step has `tool`, `args`, `result` and `at`; the call has `tool`, `args` and `at`. Any other key, a key repeated at any depth, and a name repeated in one file are refused.
- **How it runs:** each scenario starts from an empty history. Its history steps run in order through the same rules as the call. A step's `result` joins the history only after the rules allow the step. A denied history step fails the scenario and is named; it never counts as the call's expected denial, because the call never ran.
- **Expectations:** `decision` is `allow` or `deny`. `rule`, allowed only with `deny`, must be one of the rules that fired; other rules may fire too. It must name a loaded rule.
- **Times:** `at` is an ISO 8601 time with a zone. Give it on every step of a scenario or on none. Times must not decrease; steps at the same time run in the order written. A scenario that calls a tool with a windowed rule (`within`) must give times.
- **Finding files:** PATH is a file, or a folder searched recursively for `.yaml` and `.yml` files (default `policy-tests/`). Files run in path order, scenarios in the order written. Every file is checked before any scenario runs.
- **Output and exit codes:** text by default; `--format json` prints one document with `schema_version`, `outcome`, a result per scenario (expected and actual decision, firing rule ids, reason, the history step that stopped it) and `totals`. Exit 0 when every scenario passed, 1 when a scenario failed, 2 for invalid input, nothing found, rules that cannot load or an engine error. An engine error never passes, whatever was expected.
