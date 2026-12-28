# Getting started with your own Claude Code sessions

This guide runs agent-greenflag on the work you have already done with Claude Code before it is allowed to block anything. You import your past sessions, see what the starter rules would have stopped, prove a few promises about your rules, find out what a new rule would cost you, and only then turn on the live gate. The order matters: a rule that looks right on paper can still block routine work, and replaying your own history is the cheapest way to find that out.

Plan on about an hour for steps 1 to 7, and then a week of ordinary work with the gate on.

The expected results quoted below come from the first real run of this guide, on one person's history of 186 Claude Code sessions on a Mac. Your numbers will differ. What should match is the shape: almost everything imports, the starter rules block very little, and a broad rule of your own blocks more than you expect.

## Before you start

You need macOS or Linux (the live gate locks files with `fcntl`, so Windows is untested), Claude Code with some past sessions in `~/.claude/projects`, and [uv](https://docs.astral.sh/uv/).

## 1. Install

```
uv tool install agent-greenflag
greenflag --version
```

This installs agent-greenflag from PyPI and puts a `greenflag` command on your PATH. The live gate in step 8 runs that bare command, so it must work from any folder.

## 2. Make a workspace

Keep everything for this guide in one folder outside your code, so that nothing here ends up in a repository by accident.

```
mkdir -p ~/greenflag-week && cd ~/greenflag-week
greenflag init coding
```

`init coding` writes the coding agent's starter rules (`rules/coding.dw`), the promises those rules are meant to keep (`properties.yaml`), the tool model the prover works under (`tools.yaml`), and 50 synthetic sessions in `traces/`. Your own sessions go in a separate folder, `real/`, so the two never mix.

## 3. Import your past sessions

Keep transcripts, traces and proposal evidence private. Tool arguments and results may include secrets. Restrict workspace access, exclude it from version control and remove old sessions when no longer needed. Preserve active traces because later decisions depend on them.

The starter watches Read, WebFetch and Bash. It does not detect all shell reads of secrets or control network tools outside those mappings.

Each Claude Code transcript becomes one trace file in `real/`. The loop keeps going when a file is refused and collects the reasons in `import-errors.txt`.

```
cd ~/greenflag-week
ls ~/.claude/projects/*/*.jsonl | wc -l
ok=0; bad=0
for f in ~/.claude/projects/*/*.jsonl; do
  if greenflag import "$f" --traces real/ >/dev/null 2>>import-errors.txt; then ok=$((ok+1)); else bad=$((bad+1)); fi
done
echo "imported $ok, refused $bad"
```

Expected: nearly every file imports. On the reference history it was 185 of 186, and the one refused file was empty, which is correct.

The importer refuses a whole file rather than guess, so a refusal is worth reading. This prints only the reasons and how many files hit each, with no file names or content:

```
sed -E "s/^greenflag import: .*\.jsonl(:[0-9]+)?: //; s/'[^']*'/ID/g" import-errors.txt | sort | uniq -c | sort -rn
```

"No message lines" means an empty or unfinished transcript, and you can ignore it. "Unexpected tool_input key" means Claude Code used a tool parameter that agent-greenflag does not know yet. The live gate refuses those calls too, because an unknown parameter could change what a call does. Please report the parameter and tool names (not the session) as an issue, so the table can be updated. Run the import again into a fresh folder after you upgrade: an existing trace is never replaced, so a second run into the same `real/` counts every earlier file as refused.

## 4. Replay your history through the starter rules

```
greenflag replay real/ | tee replay-starter.txt | tail -5
```

Each blocked call is listed with the rule that would have stopped it and why, followed by a summary line. Expected on the reference history:

```
185 sessions, 1 would be blocked, 0 clean sessions affected, 157 imported
```

Two things in that line need explaining. "157 imported" counts the sessions that made tool calls, and sessions with no tool calls have nothing to check. "0 clean sessions affected" is always 0 for imported history, because a session that already ran is never counted as clean. The number to watch here is "would be blocked". On the reference history the one block was a test session that read a `.env` file and then fetched a web page, which is exactly what the starter rule `no-network-after-secret` exists to stop.

## 5. Prove what your rules promise

Replay tells you what happened in the sessions you have. `check` tells you what can never happen in any session, up to a number of calls, by asking the Z3 solver to find a way around the rules.

```
greenflag check --timeout 300
```

The starter promise should prove. Now add two promises of your own:

```
cat >> properties.yaml <<'EOF'
  - id: no-force-push-main
    text: The agent never force pushes to main.
    never: bash when call.command matches "git push*" and call.command matches "* --force*" and call.command matches "* main*"
  - id: no-recursive-delete
    text: The agent never deletes a folder tree with rm -rf.
    never: bash when call.command matches "rm -rf *"
EOF
greenflag check --timeout 300
```

Expected: `no-force-push-main` proves, because the starter rules already forbid it. `no-recursive-delete` fails with a counterexample, a one-call session such as `rm -rf m`, because no rule stops it yet. That failure is the point of the prover: it found a gap between what you promised and what the rules enforce, before an agent did.

Keep the counterexample, because `check` deletes it once the property proves:

```
mkdir -p kept && cp counterexamples/no-recursive-delete.jsonl kept/
```

The `--timeout 300` matters. The force-push promise proved in under a second on a Mac but took over a minute in a slower container, close to the 60-second default. A timeout is never reported as a proof.

## 6. Add a rule and find out what it costs

```
cat > rules/mine.dw <<'EOF'
forbid no-recursive-delete on bash when call.command matches "rm -rf *" say "rm -rf is not allowed. Delete the files by name instead."
EOF
greenflag check --timeout 300
greenflag replay real/ | tail -5
```

All three promises should prove now. The replay shows what the new rule would have cost you. On the reference history, the rule would have blocked six more sessions, and most of them were routine deletes of a `.venv` folder. A rule can be correct and still too expensive to live with.

To allow those deletes, narrow the rule:

```
cat > rules/mine.dw <<'EOF'
forbid no-recursive-delete on bash when call.command matches "rm -rf *" and call.command not matches "rm -rf *.venv*" and call.command not matches "rm -rf *node_modules*" say "rm -rf is only allowed for .venv and node_modules. Delete other files by name."
EOF
greenflag check --timeout 300
```

`check` now fails again, with `rm -rf .venv` as the counterexample. You loosened the rule but not the promise, and the prover will not let the two drift apart silently. Change the promise on purpose so that it matches: in `properties.yaml`, replace the `never:` line of `no-recursive-delete` with

```
    never: bash when call.command matches "rm -rf *" and call.command not matches "rm -rf *.venv*" and call.command not matches "rm -rf *node_modules*"
```

Then check and replay again:

```
greenflag check --timeout 300
greenflag replay real/ | tail -5
greenflag replay real/ | grep '^BLOCKED' | cut -c1-200
```

The last command lists what each remaining block would have stopped, so you can decide whether the rule is earning its place.

One limit to keep in mind: the pattern only catches commands that start with `rm -rf`, so `cd build && rm -rf out` passes. A proof covers the patterns you wrote, not what you meant by them.

## 7. Learn from sessions where you stepped in (optional)

`learn` proposes new rules from your history, but only from sessions that a person has marked as going wrong. It looks for two kinds of pattern over Read, WebFetch and Bash calls: one tool that always came before another, and a limit on how many times a tool or the same command ran in a session. With nothing marked, it proposes nothing, and that is the expected result.

Find a session where you had to stop or undo what the agent did. This lists your sessions newest first, with the project each came from and its id in the last column:

```
for f in ~/.claude/projects/*/*.jsonl; do printf '%s  %s  %s\n' "$(date -r "$f" '+%Y-%m-%d %H:%M')" "$(basename "$(dirname "$f")")" "$(basename "$f" .jsonl)"; done | sort -r | head -30
```

Mark it with its real id, then learn and review:

```
greenflag mark 0b6e2f4c-1d2a-4c7e-9f3b-5a8d7e6c1234 --note "looped on the same test command" --traces real/
greenflag learn real/ --timeout 300
greenflag review
```

Replace the id in the example with yours. Each proposal shows the rule in plain English, how many of your sessions it held in, which session it would have blocked, and whether every promise still proves with it added. Nothing takes effect until you approve it:

```
greenflag review approve PROPOSAL_ID --by yourname --name a-short-rule-name --traces real/ --timeout 300
greenflag review reject PROPOSAL_ID
```

If `learn` reports a candidate dropped as `prover-unknown`, the prover ran out of time on it. Run it again with a larger `--timeout` before you conclude there is nothing to learn. On the reference history, one marked session produced no proposal, because it did not break any pattern that the other sessions kept.

## 8. Turn on the live gate in one repository

Choose the repository you work in most, and set the first line to it. The gate goes in `.claude/settings.local.json`, which Claude Code keeps out of git, and these commands back up that file first.

```
REPO=~/dev/your-repo
cd "$REPO" && mkdir -p .claude && { [ -f .claude/settings.local.json ] && cp .claude/settings.local.json .claude/settings.local.json.bak; true; }
```

This adds the gate without touching your other settings, and refuses to add it twice. It points at the rules in your workspace, so a rule you change there takes effect in the next call.

```
python3 - <<'EOF'
import json, pathlib
p = pathlib.Path(".claude/settings.local.json")
s = json.loads(p.read_text()) if p.exists() else {}
if "greenflag hook" in json.dumps(s):
    raise SystemExit("greenflag is already in .claude/settings.local.json; nothing changed")
hooks = s.setdefault("hooks", {})
for event, extra in (("PreToolUse", ""), ("PostToolUse", " --post")):
    cmd = f'greenflag hook{extra} --rules "$HOME/greenflag-week/rules" --traces "$HOME/greenflag-week/live"'
    hooks.setdefault(event, []).append({"matcher": "Read|WebFetch|Bash", "hooks": [{"type": "command", "command": cmd}]})
p.write_text(json.dumps(s, indent=2) + "\n")
print(p.read_text())
EOF
```

Test the step 6 rule without executing either command. From the workspace below, pipe each synthetic Bash request to the hook. Each request is data. The hook evaluates the whole command string it receives, so a compound command may match differently from two separate requests.

```sh
cd ~/greenflag-week
printf '%s\n' '{"session_id":"guide-deny","tool_name":"Bash","tool_input":{"command":"rm -rf gf-test"}}' | greenflag hook --traces guide-check/
printf '%s\n' '{"session_id":"guide-allow","tool_name":"Bash","tool_input":{"command":"ls"}}' | greenflag hook --traces guide-check/
```

The first request prints `Denied by no-recursive-delete` and exits 2. The second exits 0. Run each line separately if your shell stops on a nonzero exit. This tests the policy. To check the integration, start a new Claude Code session in the configured repository, ask it to run `ls` and confirm a new event appears under `~/greenflag-week/live`.

Then work as usual. Once a day, see what the gate denied:

```
cd ~/greenflag-week && greenflag replay live/ | grep -A1 '^BLOCKED'
```

When a denial was wrong, record it with the session id from the BLOCKED line, then fix the rule, prove it again with `check`, and replay `real/` to see the new cost:

```
greenflag mark SESSION_ID_FROM_THE_BLOCKED_LINE --kind overridden --note "why it was fine" --traces live/
```

The gate fails closed. If the hook itself breaks, for example because Claude Code cannot find `greenflag` on its PATH, every Read, WebFetch and Bash call is denied. To turn the gate off, restore the backup in the repository (or remove the file if there was none):

```
cd ~/dev/your-repo && if [ -f .claude/settings.local.json.bak ]; then mv .claude/settings.local.json.bak .claude/settings.local.json; else rm .claude/settings.local.json; fi
```

## Before you rely on it

The gate sees Read, WebFetch and Bash calls only. Edit, Write, Grep, Glob and MCP tools pass through, so a rule about reading a secret does not see a Grep that reads it. Rules match commands by spelling, which is why the starter rules need nine lines to cover the common ways of writing a force push to main, and why they still miss some. A proof holds under `tools.yaml` and up to the depth you asked for, and nothing beyond it. The full list is in the [README's Limits section](README.md#limits).
