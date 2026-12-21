# Rules and file formats

This is the reference for writing your own rules and for reading or writing the files agent-greenflag keeps. The [README](../README.md) shows the commands; this page says exactly what each file may hold.

## Rule files (`.dw`)

A rule file holds one rule per line. Blank lines and lines that start with `#` are skipped. `hook`, `serve`, `replay`, `check` and the Python library all load either one `.dw` file or every `.dw` file in a folder, and two rules with the same id (ignoring case) are refused. The library's `load_rules` also takes several paths, to layer one pack on another.

```
version 2
forbid refund-needs-terms on refund when unseen terms_response where result.order == call.order and result.accepted == true say "no accepted terms for order {call.order}. Show the terms first."
```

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
- **Fail closed.** A condition that cannot be compared (a missing argument, a wrong type, `matches` on a non-string, a non-numeric amount in `sum`) is neither true nor false, and the rule still fires. A misspelled argument name therefore denies every call to that tool, and the reason ends with what could not be checked, such as `(could not be checked: call.comand is missing)`. Run `replay` (and `check`, which knows the declared names) before you turn a new rule on. In a `where` clause the same problem only means that earlier call does not match.
- **Time windows** need `version 2` at the top of the file. `within 1h` keeps earlier calls at most one hour before the call being decided, edge included. If a needed time is missing, unreadable or in the future, the rule denies and says why.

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

One file per session, one JSON object per line, in call order. The hook, the MCP proxy, `SessionGate` and the importer write them, and `replay`, `learn`, `diff` and `mark` read them. The session id is 1 to 64 letters, digits, `_` or `-`, and it is also the file name.

```json
{"schema_version": 1, "session": "refunds-01", "seq": 1, "ts": "2026-01-05T09:00:01Z", "tool": "refund", "args": {"order": "1000", "amount": 20}, "result": {"ok": true}, "verdict": {"allowed": true, "reason": "allowed"}, "rule_ids": []}
```

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | integer | Always `1` |
| `session` | string | The session id |
| `seq` | integer | Position in the session, from 0 |
| `ts` | string | When the call was decided, ISO 8601 with a zone (UTC from the gate) |
| `tool`, `args` | string, object | The call, with the rule tool and argument names |
| `result` | any JSON | What the tool returned, or `null` before it is recorded. Must be present |
| `verdict` | object | `allowed` (boolean) and `reason` (string) |
| `rule_ids` | list of strings | The rules that denied it, empty when allowed |

From Python, `agent_greenflag.gate.read_events` and `write_events` read and write this format, so an application that keeps its own history, as `Gate` callers do, can export it and then run `replay` and `learn` on it.

## Interventions (`interventions.jsonl`)

One file at the root of the workspace, the folder you run commands in. `mark` appends to it, and `learn` and `replay` read it. Each line marks one session where a person stepped in:

```json
{"schema_version": 1, "session": "oncall-07", "kind": "incident", "note": "rolled back without a health check"}
```

`kind` is `incident`, `reversed` or `overridden`. `note` is optional, up to 500 characters, with no control characters. The file is capped at 1 MB, a symlink is refused, and any bad line fails the whole read with its line number.

## Proving: `properties.yaml` and `tools.yaml`

Both start with `schema_version: 2`. A property's `never:` takes a rule's condition list (the part after `on`), and every tool, argument and result field that a rule or property names must be declared in `tools.yaml`. The [README](../README.md#propertiesyaml-and-toolsyaml) has an example of each.
