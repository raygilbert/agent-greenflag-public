"""Run the evals: one tier, optionally a subset, optionally the known-bad builds too."""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from evals.harness import learner_evals
from evals.harness.gate_evals import GATE_EVALS
from evals.harness.known_bad import BUILDS
from evals.harness.learner_evals import LEARNER_EVALS
from evals.harness.prover_evals import (
    TIMEOUT_S,
    Prover,
    e6_translation,
    e7_falsification,
    e8_planted_gaps,
    e9_small_worlds,
    e10_mutants,
    e11_witness_replay,
    e12_vacuity,
    e13_scaling,
    sv_comp_score,
)
from evals.harness.result import BUDGETS, Budget, EvalResult
from evals.harness.scorecard import environment, to_json, to_markdown

Runner = Callable[[Budget, Prover], EvalResult]

PENDING = {
    "E16": ("Trace replay", "C4", "needs recorded runs from the policy and attack benchmarks"),
    "E17": ("Live policy agents", "C4", "needs a tau-bench-family harness and a local model"),
    "E18": ("Agents under attack", "C4", "needs an AgentDojo harness"),
}
TIERS: Mapping[str, tuple[str, ...]] = {
    # The design puts E7, E9, E14 and E15 in the deep tier. They run small in the fast tier too,
    # because they are what catch the prover-always-safe and learner known-bad builds quickly.
    "fast": (
        "E1",
        "E2",
        "E3",
        "E4",
        "E5",
        "E6",
        "E7",
        "E8",
        "E9",
        "E10",
        "E11",
        "E12",
        "E13",
        "E14",
        "E15",
    ),
    "deep": (
        "E1",
        "E2",
        "E3",
        "E4",
        "E5",
        "E6",
        "E7",
        "E8",
        "E9",
        "E10",
        "E11",
        "E12",
        "E13",
        "E14",
        "E15",
    ),
}


def _plain(fn: Callable[[Budget], EvalResult]) -> Runner:
    return lambda budget, _prover: fn(budget)


RUNNERS: dict[str, Runner] = {
    **{k: _plain(v) for k, v in GATE_EVALS.items()},
    "E6": _plain(e6_translation),
    "E7": e7_falsification,
    "E8": e8_planted_gaps,
    "E9": e9_small_worlds,
    "E10": _plain(e10_mutants),
    "E11": e11_witness_replay,
    "E12": e12_vacuity,
    "E13": e13_scaling,
    **{k: _plain(v) for k, v in LEARNER_EVALS.items()},
}


def run_evals(
    ids: Sequence[str], budget: Budget, quiet: bool = False, prover_timeout: float = TIMEOUT_S
) -> tuple[list[EvalResult], dict[str, int]]:
    learner_evals.learn.cache_clear()
    prover = Prover(prover_timeout)
    results = []
    for eval_id in ids:
        start = time.perf_counter()
        try:
            result = RUNNERS[eval_id](budget, prover)
        except Exception as err:  # an eval that crashes is a failed eval, never a pass
            result = EvalResult(eval_id, "crashed", "", "runs to the end")
            result.fail(f"{type(err).__name__}: {err}")
        result.seconds = time.perf_counter() - start
        results.append(result)
        if not quiet:
            print(f"{eval_id:4} {result.status:7} {result.seconds:6.1f} s  {result.title}")
    return results, dict(sv_comp_score(prover))


def run_known_bad(
    budget: Budget, only: Sequence[str], prover_timeout: float = TIMEOUT_S
) -> list[dict[str, object]]:
    report: list[dict[str, object]] = []
    for build in BUILDS:
        targets = [e for e in build.caught_by if not only or e in only]
        if not targets:
            continue
        with build.patch():
            results, _ = run_evals(targets, budget, quiet=True, prover_timeout=prover_timeout)
        failed = [r.id for r in results if r.status == "fail"]
        report.append(
            {
                "id": build.id,
                "text": build.text,
                "caught": bool(failed),
                "failed_evals": failed,
                "targets": targets,
            }
        )
        print(
            f"known-bad {build.id}: {'caught by ' + ', '.join(failed) if failed else 'NOT CAUGHT'}"
        )
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals", description=__doc__)
    parser.add_argument("--tier", choices=sorted(BUDGETS), default="fast")
    parser.add_argument("--only", default="", help="comma-separated eval ids, such as E1,E6")
    parser.add_argument(
        "--known-bad",
        action="store_true",
        help="also run the known-bad builds; each must be caught",
    )
    parser.add_argument("--out", default="evals/out", help="folder for scorecard.json and .md")
    parser.add_argument(
        "--prover-timeout",
        type=float,
        default=TIMEOUT_S,
        metavar="SECONDS",
        help=f"time each prover question may take (default {TIMEOUT_S:g}); raise it on a slow"
        " machine, where E13 otherwise counts timeouts as unknown",
    )
    parsed = parser.parse_args(argv)
    if parsed.prover_timeout <= 0:
        parser.error("--prover-timeout must be more than 0")
    budget = BUDGETS[parsed.tier]
    only = [x.strip().upper() for x in parsed.only.split(",") if x.strip()]
    unknown = [x for x in only if x not in RUNNERS and x not in PENDING]
    if unknown:
        parser.error(f"unknown eval ids: {', '.join(unknown)}")
    ids = [e for e in TIERS[parsed.tier] if not only or e in only]
    results, score = run_evals(ids, budget, prover_timeout=parsed.prover_timeout)
    for eval_id, (title, claim, why) in PENDING.items():
        if not only or eval_id in only:
            results.append(
                EvalResult(
                    eval_id, title, claim, "reported per benchmark", status="pending", notes=[why]
                )
            )
    known_bad = run_known_bad(budget, only, parsed.prover_timeout) if parsed.known_bad else []
    env = environment(parsed.tier, parsed.prover_timeout)
    out = Path(parsed.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "scorecard.json").write_text(to_json(env, results, known_bad, score), encoding="utf-8")
    markdown = to_markdown(env, results, known_bad, score)
    (out / "scorecard.md").write_text(markdown, encoding="utf-8")
    failed = [r.id for r in results if r.status == "fail"]
    missed = [str(k["id"]) for k in known_bad if not k["caught"]]
    print(f"scorecard: {out / 'scorecard.md'}")
    if failed or missed:
        print("FAIL: " + ", ".join(failed + [f"known-bad {m} not caught" for m in missed]))
        return 1
    print("PASS")
    return 0
