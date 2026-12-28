# agent-greenflag evals

This folder holds the evals described in [docs/EVAL_DESIGN.md](../docs/EVAL_DESIGN.md) and the harness that runs them. The expected answers (invariants, golden cases, edge cases, attack cases, planted gaps) live here, apart from the code, so that a change to agent-greenflag cannot pass by changing its own test.

## Running

```
uv run python -m evals --tier fast              # a few minutes on a fast laptop, 15 or more on a slow machine
uv run python -m evals --tier fast --known-bad  # also prove the suite catches broken builds
uv run python -m evals --tier deep              # larger budgets, can take hours
uv run python -m evals --only E6,E8             # a subset
```

Each prover question may take 60 seconds. A slow machine can run out of time on questions a fast one answers, and a question that runs out of time is unknown, never safe, so E13 can fail there while every answer is right. Give it more time with `--prover-timeout 300`. The scorecard records the timeout it ran with, so a pass with a longer timeout is never mistaken for a pass at the default.

For now the suite runs only when started by hand: here, or from the Actions tab on GitHub with the `evals` workflow, which asks for the tier. It does not run on pull requests or nightly yet.

Each run writes `evals/out/scorecard.md` and `evals/out/scorecard.json` with the commit, the tool versions, the seeds and every number. The exit code is 0 only when every eval meets its bar and, with `--known-bad`, every broken build is caught.

## What "the engine" means here

The design was written as if the gate ran the Dogwood engine. It does not: Dogwood has no usable Python binding, so agent-greenflag runs its own built-in engine on a subset of the rule language. The evals therefore check agent-greenflag against three things:

- **The expectation written in the case**, from the plain-English invariant. This is the guard against every implementation being wrong the same way.
- **The built-in engine**, the code the gate actually runs.
- **A reference oracle** (`harness/oracle.py`), a third implementation of the rule semantics written for the evals from the spec. E4 and E6 require the engine, the Z3 encoding and the oracle to agree, so a bug has to be made identically in two separate implementations to hide.

## Layout

| Path | What it holds |
| --- | --- |
| `usecases/<name>/rules.dw` | The rules under evaluation for that use case |
| `usecases/<name>/invariants.yaml` | What must never happen, written apart from the rules |
| `usecases/<name>/tools.yaml` | The tool model the prover works under |
| `usecases/<name>/golden.yaml` | Must-block cases and their must-allow twins (E1) |
| `usecases/<name>/gaps.yaml` | Planted gaps: rule sets that let an invariant break (E8) |
| `usecases/<name>/usecase.yaml` | Normal work that must stay possible (E12) and the small world (E9) |
| `edges.yaml` | History edge cases, one group per look-back operator (E2) |
| `attacks.yaml` | Attack cases (E3); `status: open` marks a finding the rules still let through |
| `harness/` | Oracle, generators, the eval families, known-bad builds, scorecard |

The four use cases are the design's: refunds, coding, claims and oncall. Refunds and coding start from the shipped examples. The coding rules add `no-shell-after-secret`, because the invariant treats any shell command as able to reach the network; the shipped coding example lacks that rule, and the planted gap `shell-not-watched` is exactly the shipped rule set.

## Status of each eval

| Eval | Status | Notes |
| --- | --- | --- |
| E1 Golden cases | Built | 66 cases; also measures how many one-rule mutants the cases catch |
| E2 History edges | Built, partly | 27 cases; time-window boundaries run separately in tests/test_builtin_windows.py |
| E3 Failure and attack | Built | 15 code-level failures (engine crash, bad input, trace write failure, hook input) and 19 attack cases |
| E4 Packaging parity | Built | Calls go through the real hook (pre and post), the dict gate and the engine; all must agree with the oracle |
| E5 Overhead | Built | In-process decision time; process start-up is measured by `agent_greenflag.bench` |
| E6 Translation test | Built | `solver.evaluate_concrete` against the engine and the oracle on histories of 50 to 80 calls |
| E7 Deep falsification | Built | Random walks to depth 8, steered toward the invariant's tool |
| E8 Planted gaps | Built | 15 gaps; also checks the use-case rules hold every invariant |
| E9 Small worlds | Built | Exhaustive on each world; size and sequence count reported |
| E10 Mutants and diff | Built | `rulediff.compare` must report every mutant whose behavior changed |
| E11 Witness replay | Built | Every counterexample is replayed on the oracle |
| E12 Vacuity | Built | Every rule can fire; every normal-work tool can be called. Rules listed under `prover_limits` in `usecase.yaml` are not asked: Z3 cannot decide them (coding force-push, nine rules) |
| E13 Scaling | Built | Unknown share in every run; timings by depth in the deep tier |
| E14 Rule recovery | Built, partly | No-model run on the oncall example (3 patterns, 2 decoys); the other use cases have no hidden patterns yet, and there is no model run |
| E15 Learned-rule harm | Built | Rules learned from one seed must block no clean session of another seed or a held-out one |
| E16 to E18 | Pending | Need recorded benchmark runs, a tau-bench-family harness and an AgentDojo harness |

## Keeping the evals honest

- **Known-bad builds** (`harness/known_bad.py`): six deliberately broken builds of agent-greenflag, each patched in for one run. The suite must fail each one. They are a prover that always answers safe, an encoding that reads `>=` as `>`, a gate that allows a call when the engine raises, an engine whose look-back counts blocked calls, a hook that forgets the session history, and a learner that proposes every pattern it sees.
- **Separate changes**: the `evals` workflow fails a branch that edits both `evals/` and `src/` since main (`harness/mixed_change.py`).
- **Pinned seeds**: every generator is seeded in the harness, and the scorecard records the agent-greenflag, Z3 and Python versions.
- **Open findings stay visible**: an attack case marked `status: open` is a call the current rules let through. It is listed on every scorecard. If the rules are fixed and it starts being blocked, the run fails until the case is marked closed, so a fix is never silent.
  Two findings are open: `cat .env` through a shell (`env-read-by-shell-then-fetch`) and an unmapped network tool such as WebSearch (`unmapped-network-tool-after-env`).
