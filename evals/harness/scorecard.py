"""The scorecard: every number a run produced, with what it ran on, as JSON and Markdown."""

from __future__ import annotations

import json
import platform
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

from evals.harness.result import EvalResult

REPO = Path(__file__).resolve().parents[2]


def commit() -> str:
    """The checked-out commit, read from .git without running git."""
    git = REPO / ".git"
    try:
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref: "):
            return head
        ref = head[5:]
        loose = git / ref
        if loose.exists():
            return loose.read_text(encoding="utf-8").strip()
        for line in (git / "packed-refs").read_text(encoding="utf-8").splitlines():
            if line.endswith(" " + ref):
                return line.split()[0]
    except OSError:
        pass
    return "unknown"


def environment(tier: str, prover_timeout: float) -> dict[str, str]:
    return {
        "tier": tier,
        "prover timeout per question (s)": f"{prover_timeout:g}",
        "commit": commit(),
        "when (UTC)": datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
        "agent-greenflag": version("agent-greenflag"),
        "z3": version("z3-solver"),
        "python": sys.version.split()[0],
        "platform": platform.platform(terse=True),
        "seeds": "fixed in the harness: one per eval (E4=4, E6=6, E7=7, E10=10)",
    }


def to_json(
    env: Mapping[str, str],
    results: Sequence[EvalResult],
    known_bad: Sequence[Mapping[str, object]],
    score: Mapping[str, int],
) -> str:
    return json.dumps(
        {
            "environment": env,
            "results": [r.__dict__ for r in results],
            "known_bad": list(known_bad),
            "sv_comp": score,
        },
        indent=2,
        sort_keys=False,
        default=str,
    )


def to_markdown(
    env: Mapping[str, str],
    results: Sequence[EvalResult],
    known_bad: Sequence[Mapping[str, object]],
    score: Mapping[str, int],
) -> str:
    failing = [r for r in results if r.status == "fail"]
    missed = [k for k in known_bad if not k["caught"]]
    verdict = "FAIL" if failing or missed else "PASS"
    lines = [f"# agent-greenflag eval scorecard: {verdict}", ""]
    lines += [f"- {k}: {v}" for k, v in env.items()]
    lines += [
        "",
        "| Eval | Claim | Status | Bar | Key numbers |",
        "| --- | --- | --- | --- | --- |",
    ]
    for r in results:
        numbers = "; ".join(f"{k}: {v}" for k, v in list(r.metrics.items())[:4])
        lines.append(f"| {r.id} {r.title} | {r.claim} | {r.status} | {r.bar} | {numbers} |")
    if score:
        lines += [
            "",
            "SV-COMP-style score over planted gaps: "
            + ", ".join(f"{k} {v}" for k, v in score.items()),
        ]
    if known_bad:
        lines += ["", "## Known-bad builds", "", "| Build | Caught | By |", "| --- | --- | --- |"]
        for k in known_bad:
            by = (
                ", ".join(str(x) for x in k["failed_evals"])
                if isinstance(k["failed_evals"], list)
                else ""
            )
            lines.append(f"| {k['id']} | {'yes' if k['caught'] else 'NO'} | {by} |")
    for r in results:
        if not (r.failures or r.open_findings or r.notes or r.metrics):
            continue
        lines += ["", f"## {r.id} {r.title} ({r.status}, {r.seconds:.1f} s)", ""]
        lines += [f"- {k}: {v}" for k, v in r.metrics.items()]
        if r.failures:
            lines += ["", "Failures:"] + [f"- {f}" for f in r.failures]
        if r.open_findings:
            lines += ["", "Open findings (calls the current rules let through):"]
            lines += [f"- {f}" for f in r.open_findings]
        if r.notes:
            lines += ["", "Notes:"] + [f"- {n}" for n in r.notes]
    return "\n".join(lines) + "\n"
