"""Latency benchmark: in-process Gate.decide() on the refunds and coding example gates, plus the
cold start of `greenflag hook` as a real subprocess.

Reported, not gated: the exit code is 0 whatever the numbers are (1 only if a subprocess hangs).
The 10 ms target is compared and printed, never enforced. The workload is fixed (no random
seed, no wall-clock input), so two runs on the same machine differ only by timing noise.

This module is a composition root for the examples (see tests/test_architecture.py, rules 1 and
3). It builds its gates from the same rule text as agent_greenflag.examples_support.
"""

from __future__ import annotations

import argparse
import math
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from time import perf_counter_ns

from agent_greenflag.console_script import CONSOLE_SCRIPT
from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.examples.rules import CODING_RULES, REFUND_RULES
from agent_greenflag.gate.core import Gate
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.rules import parse_rules

TARGET_P95_MS = 10
DEFAULT_DECISIONS = 1000
WARM_UP_DECISIONS = 100
CALLS_IN_SESSION = 20
COLD_START_RUNS = 20
BENCH_SESSION = "bench"
SESSION_TS = "2026-01-05T09:00:00Z"
COLD_START_PAYLOAD = (
    '{"session_id": "bench", "tool_name": "Read", "tool_input": {"file_path": "README.md"}}'
)
COLD_START_TIMEOUT_SECONDS = 30


def _event(seq: int, call: Call, result: object) -> Event:
    verdict = Verdict(allowed=True, rule_ids=(), reason="")
    return Event(
        session=BENCH_SESSION, seq=seq, ts=SESSION_TS, call=call, result=result, verdict=verdict
    )


def _refunds_engine() -> BuiltinEngine:
    return BuiltinEngine(parse_rules(REFUND_RULES, source="refunds"))


def _coding_engine() -> BuiltinEngine:
    return BuiltinEngine(parse_rules(CODING_RULES, source="coding"))


def _refunds_workload() -> tuple[Gate, list[Event], list[Call]]:
    """A 20-call refunds history, and 20 refund calls to cycle.

    The history holds 18 accepted terms_response results (orders 1000-1017) and 2 refunds of 50
    (total 100). The calls are refunds on orders 1000-1019 at 50 and 120 alternately. Orders
    1018-1019 have no terms (denied by refund-needs-terms). An amount of 120 on top of 100 goes
    past the 200 cap (denied by refund-session-cap). The rest are allowed, so both paths run.
    """
    gate = Gate(_refunds_engine())
    history: list[Event] = []
    for k in range(18):
        result = {"order": str(1000 + k), "accepted": True}
        history.append(
            _event(len(history), Call("terms_response", {"order": str(1000 + k)}), result)
        )
    for k in range(2):
        refund = Call("refund", {"order": str(1000 + k), "amount": 50})
        history.append(_event(len(history), refund, {"ok": True}))
    calls = [
        Call("refund", {"order": str(1000 + k), "amount": 50 if k % 2 == 0 else 120})
        for k in range(20)
    ]
    return gate, history, calls


def _coding_workload() -> tuple[Gate, list[Event], list[Call]]:
    """A 20-call coding history of reads and commands, and 20 commands to cycle."""
    gate = Gate(_coding_engine())
    shapes = [
        Call("read", {"path": "README.md"}),
        Call("bash", {"command": "git status"}),
        Call("bash", {"command": "git push --force origin main"}),
        Call("web_fetch", {"url": "https://example.com/docs"}),
        Call("bash", {"command": "git push origin feature/bench"}),
    ]
    history = [_event(seq, shapes[seq % len(shapes)], None) for seq in range(CALLS_IN_SESSION)]
    calls = [shapes[k % len(shapes)] for k in range(20)]
    return gate, history, calls


def _percentile_ms(sorted_ns: list[int], pct: int) -> float:
    """Nearest-rank percentile, in milliseconds."""
    rank = math.ceil(pct / 100 * len(sorted_ns))
    return sorted_ns[max(rank - 1, 0)] / 1_000_000


def _measure_decisions(
    gate: Gate, history: list[Event], calls: list[Call], decisions: int
) -> tuple[list[int], int]:
    """Time decisions; return (nanoseconds per decision, number of denials)."""
    for i in range(WARM_UP_DECISIONS):
        gate.decide(history, calls[i % len(calls)])
    samples: list[int] = []
    denied = 0
    for i in range(decisions):
        call = calls[i % len(calls)]
        start = perf_counter_ns()
        verdict = gate.decide(history, call, session=BENCH_SESSION)
        samples.append(perf_counter_ns() - start)
        denied += not verdict.allowed
    return samples, denied


def _report_gate(name: str, samples: list[int], denied: int) -> str:
    ordered = sorted(samples)
    p50 = _percentile_ms(ordered, 50)
    p95 = _percentile_ms(ordered, 95)
    p99 = _percentile_ms(ordered, 99)
    worst = ordered[-1] / 1_000_000
    return (
        f"{name}: p50 {p50:.3f} ms  p95 {p95:.3f} ms  p99 {p99:.3f} ms  max {worst:.3f} ms"
        f"  (denied {denied} of {len(samples)})"
    )


def _cold_start(runs: int) -> tuple[list[int], int]:
    """Time `greenflag hook` as a real subprocess; return (nanoseconds per run, runs exit 0)."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        subprocess.run(
            [str(CONSOLE_SCRIPT), "init", "coding"],
            cwd=folder,
            capture_output=True,
            check=True,
            timeout=COLD_START_TIMEOUT_SECONDS,
        )
        samples: list[int] = []
        passed = 0
        for _ in range(runs):
            start = perf_counter_ns()
            done = subprocess.run(
                [str(CONSOLE_SCRIPT), "hook"],
                cwd=folder,
                input=COLD_START_PAYLOAD,
                capture_output=True,
                text=True,
                check=False,
                timeout=COLD_START_TIMEOUT_SECONDS,
            )
            samples.append(perf_counter_ns() - start)
            passed += done.returncode == 0
        return samples, passed


def main(argv: Sequence[str]) -> int:
    """Print the latency report. Returns 0 whatever the numbers are; 1 if a cold start times out."""
    parser = argparse.ArgumentParser(prog="greenflag bench", description=__doc__.splitlines()[0])
    parser.add_argument("--decisions", type=int, default=DEFAULT_DECISIONS)
    args = parser.parse_args(list(argv))
    if args.decisions < 1:
        parser.error("--decisions must be at least 1")

    print(
        f"in-process Gate.decide(): {args.decisions} decisions on a {CALLS_IN_SESSION}-call "
        f"session, {WARM_UP_DECISIONS} warm-up decisions not timed"
    )
    refunds_gate, refunds_history, refunds_calls = _refunds_workload()
    refund_samples, refund_denied = _measure_decisions(
        refunds_gate, refunds_history, refunds_calls, args.decisions
    )
    coding_gate, coding_history, coding_calls = _coding_workload()
    coding_samples, coding_denied = _measure_decisions(
        coding_gate, coding_history, coding_calls, args.decisions
    )
    print(_report_gate("refunds example", refund_samples, refund_denied))
    print(_report_gate("coding example", coding_samples, coding_denied))

    p95 = _percentile_ms(sorted(refund_samples), 95)
    verdict_word = "within" if p95 <= TARGET_P95_MS else "over"
    print(f"p95 {p95:.3f} ms (target {TARGET_P95_MS} ms): {verdict_word}")

    try:
        cold_samples, passed = _cold_start(COLD_START_RUNS)
    except subprocess.TimeoutExpired as err:
        print(
            f"greenflag bench: `greenflag {' '.join(err.cmd[1:])}` timed out after "
            f"{COLD_START_TIMEOUT_SECONDS} s",
            file=sys.stderr,
        )
        return 1
    cold_sorted = sorted(cold_samples)
    print(
        f"hook process cold start (includes Python startup), {COLD_START_RUNS} runs: "
        f"median {_percentile_ms(cold_sorted, 50):.1f} ms, "
        f"p95 {_percentile_ms(cold_sorted, 95):.1f} ms (runs exit 0: {passed} of {COLD_START_RUNS})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
