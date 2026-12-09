"""C3, the learner helps: E14 rule recovery and E15 learned-rule harm, with no model.

Both run the shipped CLI in-process (`greenflag init oncall --seed N`, then `agent-greenflag
learn`) on the oncall example, whose three planted patterns and two decoys are documented in
agent_greenflag.examples.oncall. The other use cases have no hidden patterns yet (see the README).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from agent_greenflag import cli
from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.examples import oncall
from agent_greenflag.examples.rules import ONCALL_RULES
from agent_greenflag.model import Event
from agent_greenflag.rules import Rule, parse_rules
from evals.harness.result import Budget, EvalResult

RECALL_BAR = 0.75
MAX_DECOYS = 1
HELD_OUT_OFFSET = 100  # E15 also replays a seed no learner run ever saw


@contextlib.contextmanager
def _inside(folder: Path) -> Iterator[None]:
    old = Path.cwd()
    os.chdir(folder)
    try:
        yield
    finally:
        os.chdir(old)


@dataclass(frozen=True)
class Learned:
    seed: int
    rules: tuple[Rule, ...]
    exit_code: int


@cache
def learn(seed: int) -> Learned:
    """Run init and learn for one seed. The runner clears this cache before each run."""
    with tempfile.TemporaryDirectory() as tmp, _inside(Path(tmp)):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            init = cli.main(["init", "oncall", "--seed", str(seed)])
            code = cli.main(["learn", "traces/"]) if init == 0 else init
        texts = [
            str(json.loads(path.read_text(encoding="utf-8"))["rule"])
            for path in sorted(Path("proposals").glob("learned-*.json"))
        ]
    rules = tuple(r for text in texts for r in parse_rules(text, source=f"seed {seed}"))
    return Learned(seed, rules, code)


def _verdicts(rules: Sequence[Rule], events: Sequence[Event]) -> list[bool]:
    engine = BuiltinEngine(rules)
    history: list[Event] = []
    out = []
    for event in events:
        verdict = engine.evaluate(history, event.call)
        out.append(verdict.allowed)
        history.append(Event(event.session, event.seq, event.ts, event.call, event.result, verdict))
    return out


def _corpus() -> list[list[Event]]:
    return [s for seed in (1, 2, 3, 4) for s in oncall.sessions(seed)]


def _same_behavior(a: Rule, b: Rule, corpus: Sequence[Sequence[Event]]) -> bool:
    if a.tool == b.tool and a.conditions == b.conditions:
        return True
    return a.tool == b.tool and all(_verdicts([a], s) == _verdicts([b], s) for s in corpus)


def e14_recovery(budget: Budget) -> EvalResult:
    result = EvalResult(
        "E14",
        "Rule recovery (no model)",
        "C3",
        "recall at least 75% and at most 1 decoy per seed (proposed)",
    )
    planted = [parse_rules(p.rule, source=p.rule_id)[0] for p in oncall.PLANTED]
    corpus = _corpus()
    for seed in budget.learner_seeds:
        learned = learn(seed)
        if learned.exit_code != 0:
            result.fail(f"seed {seed}: learn exited {learned.exit_code}")
            continue
        hits = {p.rule_id for p in planted for r in learned.rules if _same_behavior(p, r, corpus)}
        stray = [r for r in learned.rules if not any(_same_behavior(p, r, corpus) for p in planted)]
        recall = len(hits) / len(planted)
        result.metrics[f"seed {seed}"] = (
            f"{len(learned.rules)} proposed, {len(hits)} of {len(planted)} planted found, "
            f"{len(stray)} decoy or noise"
        )
        if recall < RECALL_BAR:
            result.fail(
                f"seed {seed}: recall {recall:.0%}, bar 75%; missed "
                f"{sorted({p.rule_id for p in planted} - hits)}"
            )
        if len(stray) > MAX_DECOYS:
            result.fail(
                f"seed {seed}: {len(stray)} proposals match no planted pattern: "
                + "; ".join(f"{r.tool} when {r.conditions}" for r in stray[:3])
            )
    result.notes.append(
        "only the oncall example has hidden patterns; the design's 24 patterns "
        "across four use cases and the local-model run are pending"
    )
    return result


def e15_harm(budget: Budget) -> EvalResult:
    result = EvalResult(
        "E15",
        "Learned-rule harm",
        "C3",
        "0 clean sessions blocked by learned rules, on seeds they were not learned from",
    )
    baseline = parse_rules(ONCALL_RULES, source="oncall baseline")
    checked = blocked = 0
    seeds = list(budget.learner_seeds)
    for seed in seeds:
        learned = learn(seed)
        rules = (*baseline, *learned.rules)
        others = [s for s in seeds if s != seed] + [seed + HELD_OUT_OFFSET]
        for other in others:
            incidents = {str(row["session"]) for row in oncall.interventions(other)}
            for events in oncall.sessions(other):
                if not events or events[0].session in incidents:
                    continue
                checked += 1
                if not all(_verdicts(rules, events)):
                    blocked += 1
                    result.fail(
                        f"rules learned from seed {seed} block clean session "
                        f"{events[0].session} of seed {other}"
                    )
    result.metrics.update({"clean sessions replayed": checked, "blocked": blocked})
    return result


LEARNER_EVALS = {"E14": e14_recovery, "E15": e15_harm}
