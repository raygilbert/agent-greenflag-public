"""Gate an agent that is not Claude Code, from Python.

Any agent loop that calls tools can ask agent-greenflag first. This one is scripted, so it runs
with no model and no network: an assistant updates shared records, and two rules keep it honest.

- it may only propose a change to a record it has read in this session;
- it may propose at most 2 changes to one record per session.

Run it from the repository: uv run python examples/python_agent.py
Each session's decisions land in a temporary traces folder, in the same files the Claude Code
hook writes, so `greenflag replay` can read them.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Mapping

from agent_greenflag.gate import SessionGate, rules_from_text

RULES = "\n".join(
    (
        "forbid propose-needs-read on propose when unseen read_record "
        "where arg.record == call.record "
        'say "read record {call.record} before proposing a change to it."',
        "forbid propose-cap on propose when count propose "
        "where arg.record == call.record >= 2 "
        'say "record {call.record} already has 2 proposals in this session."',
    )
)

RECORDS = {"mother": {"bp": "128/82"}, "father": {"bp": "135/88"}}

Tool = Callable[[Mapping[str, object]], object]
TOOLS: dict[str, Tool] = {
    "read_record": lambda args: RECORDS[str(args["record"])],
    "propose": lambda args: {"queued": True, "record": args["record"]},
}

# What a model might ask for, in order. The second call aims at a record it never read.
PLAN = [
    {"tool": "read_record", "args": {"record": "mother"}},
    {"tool": "propose", "args": {"record": "father", "bp": "131/80"}},
    {"tool": "propose", "args": {"record": "mother", "bp": "131/80"}},
    {"tool": "propose", "args": {"record": "mother", "bp": "131/81"}},
    {"tool": "propose", "args": {"record": "mother", "bp": "131/82"}},
]


def run(traces: str) -> list[str]:
    """Run the scripted agent once and return one line per call."""
    gate = SessionGate(rules_from_text(RULES, source="python_agent"), traces)
    lines = []
    for call in PLAN:
        args = call["args"]
        assert isinstance(args, dict)
        verdict = gate.decide("demo", call)
        if not verdict.allowed:
            # Hand the reason back to the model as the tool's answer, so it can change course.
            lines.append(f"DENY  {call['tool']} {args}: {verdict.reason}")
            continue
        result = TOOLS[str(call["tool"])](args)
        gate.record_result("demo", call, result)
        lines.append(f"ALLOW {call['tool']} {args}")
    return lines


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        for line in run(folder):
            print(line)
