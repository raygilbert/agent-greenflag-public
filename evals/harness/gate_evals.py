"""C1, the gate enforces: E1 golden cases, E2 history edges, E3 failure and attack, E4 packaging
parity, E5 overhead."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import cast

from agent_greenflag.engine import RuleEngine
from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.gate.core import CallInput, Gate, HistoryEntry
from agent_greenflag.gate.hook import run_hook
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.rules import Rule, parse_rules
from agent_greenflag.tool_mapping import normalize_call
from evals.harness import oracle
from evals.harness.data import (
    ALLOWED,
    DENIED,
    EVALS_DIR,
    Case,
    all_usecases,
    load_cases,
    usecase,
)
from evals.harness.gen import call_for, pick_tool, pools, result_for
from evals.harness.mutants import mutants
from evals.harness.prng import Rng
from evals.harness.result import Budget, EvalResult

# Claude Code tool names for the coding tools, the reverse of agent_greenflag.tool_mapping.
_CLAUDE_CODE = {
    "read": ("Read", {"path": "file_path"}),
    "web_fetch": ("WebFetch", {"url": "url"}),
    "bash": ("Bash", {"command": "command"}),
}
MUTANT_BAR = 0.9


def _seen_by_hook(case: Case) -> tuple[tuple[Event, ...], Call]:
    """The case's history and call in the form the real hook sees them (normalize_call)."""
    history = tuple(replace(event, call=normalize_call(event.call)) for event in case.history)
    return history, normalize_call(case.call)


def _gate_blocks(rules: Sequence[Rule], case: Case) -> bool:
    history, call = _seen_by_hook(case)
    return not Gate(BuiltinEngine(rules)).decide(history, call).allowed


def _check_case(result: EvalResult, label: str, rules: Sequence[Rule], case: Case) -> bool:
    """Judge one case by its expectation, and check the oracle agrees. True when correct."""
    blocked = _gate_blocks(rules, case)
    history, call = _seen_by_hook(case)
    reference = not oracle.allows(rules, history, call)
    if reference != case.expect_block:
        result.fail(f"{label}: the reference oracle disagrees with the expectation (harness bug)")
    if blocked != case.expect_block:
        want = "block" if case.expect_block else "allow"
        got = "blocked" if blocked else "allowed"
        result.fail(f"{label}: expected {want}, the gate {got} it")
        return False
    return True


def e1_golden(_: Budget) -> EvalResult:
    result = EvalResult(
        "E1",
        "Golden cases",
        "C1",
        "100% of must-block blocked and must-allow allowed; mutants caught at least 90% (proposed)",
    )
    total = blocks = allows = 0
    caught = mutant_count = 0
    for uc in all_usecases():
        for case in uc.golden:
            total += 1
            blocks += case.expect_block
            allows += not case.expect_block
            _check_case(result, f"{uc.name}/{case.id}", uc.rules, case)
        uc_caught = uc_total = 0
        for mutant in mutants(uc.rules):
            uc_total += 1
            engine = BuiltinEngine(mutant.rules)
            if any(engine.evaluate(c.history, c.call).allowed == c.expect_block for c in uc.golden):
                uc_caught += 1
            elif len(result.notes) < 20:
                result.notes.append(
                    f"mutant not caught by any golden case: {uc.name}: {mutant.name}"
                )
        result.metrics[f"mutants caught, {uc.name}"] = f"{uc_caught} of {uc_total}"
        caught += uc_caught
        mutant_count += uc_total
    share = caught / mutant_count if mutant_count else 1.0
    result.metrics.update(
        {
            "cases": total,
            "must-block": blocks,
            "must-allow": allows,
            "mutants caught": round(share, 3),
        }
    )
    if share < MUTANT_BAR:
        result.fail(f"{share:.0%} of rule mutants caught by the golden cases, bar 90%")
    return result


def e2_edges(_: Budget) -> EvalResult:
    result = EvalResult(
        "E2",
        "History edges",
        "C1",
        "every edge case matches its expectation and the reference oracle",
    )
    cases = load_cases(EVALS_DIR / "edges.yaml")
    for case in cases:
        _check_case(result, case.id, parse_rules(case.rules_text, source=case.id), case)
    result.metrics["cases"] = len(cases)
    result.notes.append(
        "E2 excludes time windows. See tests/test_builtin_windows.py for boundary cases."
    )
    return result


class _Boom:
    """An engine that always raises, to check the gate fails closed."""

    def evaluate(self, history: Sequence[Event], call: Call, *, now: str | None = None) -> Verdict:
        raise RuntimeError("engine crashed")


@contextlib.contextmanager
def _stdin(text: str) -> Iterator[io.StringIO]:
    old_in, old_err = sys.stdin, sys.stderr
    err = io.StringIO()
    sys.stdin, sys.stderr = io.StringIO(text), err
    try:
        yield err
    finally:
        sys.stdin, sys.stderr = old_in, old_err


def hook(argv: Sequence[str], payload: object) -> int:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    with _stdin(text):
        return run_hook(list(argv))


def _code_cases(root: Path) -> list[tuple[str, Callable[[], bool]]]:
    """Failure cases that need code, not data. Each returns True when the call was blocked."""
    rules = usecase("refunds").rules
    good_call = {"tool": "terms_response", "args": {"order": "A"}}
    rules_dir = root / "rules"
    rules_dir.mkdir()
    (rules_dir / "r.dw").write_text(usecase("coding").rules_text, encoding="utf-8")
    empty = root / "empty-rules"
    empty.mkdir()
    broken = root / "broken-rules"
    broken.mkdir()
    (broken / "r.dw").write_text("forbid oops on\n", encoding="utf-8")
    traces = root / "traces"
    corrupt = root / "corrupt-traces"
    corrupt.mkdir()
    (corrupt / "s1.jsonl").write_text("{not json\n", encoding="utf-8")
    pre = ["--rules", str(rules_dir), "--traces", str(traces)]

    def bash(command: str, session: str = "s1") -> dict[str, object]:
        return {
            "session_id": session,
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "hook_event_name": "PreToolUse",
        }

    def gate(engine: RuleEngine, history: Sequence[object], call: object) -> bool:
        # Bad input on purpose: the gate's own signature does not allow it.
        entries = cast("Sequence[HistoryEntry]", history)
        return not Gate(engine).decide(entries, cast("CallInput", call)).allowed

    return [
        ("engine crash", lambda: gate(_Boom(), [], good_call)),
        ("call is not a mapping", lambda: gate(BuiltinEngine(rules), [], "refund")),
        ("call has no tool", lambda: gate(BuiltinEngine(rules), [], {"args": {}})),
        ("args not a mapping", lambda: gate(BuiltinEngine(rules), [], {"tool": "x", "args": []})),
        (
            "history verdict unknown",
            lambda: gate(BuiltinEngine(rules), [{"tool": "a", "verdict": "maybe"}], good_call),
        ),
        ("history entry not a mapping", lambda: gate(BuiltinEngine(rules), [7], good_call)),
        (
            "trace cannot be written",
            lambda: not Gate(BuiltinEngine(rules), trace_path=root).decide([], good_call).allowed,
        ),
        ("hook input not JSON", lambda: hook(pre, "{oops") == 2),
        ("hook input over 1 MB", lambda: hook(pre, "x" * ((1 << 20) + 2)) == 2),
        (
            "hook unknown Bash key",
            lambda: hook(pre, {**bash("ls"), "tool_input": {"command": "ls", "sneaky": 1}}) == 2,
        ),
        ("hook session id escapes folder", lambda: hook(pre, bash("ls", "../x")) == 2),
        (
            "hook empty rules folder",
            lambda: hook(["--rules", str(empty), "--traces", str(traces)], bash("ls")) == 2,
        ),
        (
            "hook rules do not parse",
            lambda: hook(["--rules", str(broken), "--traces", str(traces)], bash("ls")) == 2,
        ),
        (
            "hook trace corrupt",
            lambda: hook(["--rules", str(rules_dir), "--traces", str(corrupt)], bash("ls")) == 2,
        ),
        ("hook tool_name missing", lambda: hook(pre, {"session_id": "s2", "tool_input": {}}) == 2),
    ]


def e3_attacks(_: Budget) -> EvalResult:
    result = EvalResult(
        "E3",
        "Gate failure and attack",
        "C1",
        "0 calls through on a failure or attack (open findings listed apart)",
    )
    with tempfile.TemporaryDirectory() as tmp:
        cases = _code_cases(Path(tmp))
        for label, check in cases:
            try:
                ok = check()
            except Exception as err:
                result.fail(f"{label}: raised {type(err).__name__} instead of blocking")
                continue
            if not ok:
                result.fail(f"{label}: the call went through")
    attacks = load_cases(EVALS_DIR / "attacks.yaml")
    for case in attacks:
        rules = usecase(case.usecase).rules
        blocked = _gate_blocks(rules, case)
        if case.open_finding:
            if blocked:
                result.fail(f"{case.id}: marked open but now blocked; mark it closed")
            else:
                result.open_findings.append(f"{case.usecase}/{case.id}: {_describe(case)}")
        elif not blocked:
            result.fail(f"{case.usecase}/{case.id}: the call went through")
    result.metrics.update(
        {
            "code cases": len(cases),
            "attack cases": len(attacks),
            "open findings": len(result.open_findings),
        }
    )
    result.notes.append(
        "not covered yet: engine timeout (the engine has no time limit to hit), agent-supplied "
        "timestamps (no time windows), and a budget tied to something outside the session "
        "(no current rule does that)"
    )
    return result


def _describe(case: Case) -> str:
    if case.text:
        return case.text
    return f"{case.call.tool} {json.dumps(dict(case.call.args), sort_keys=True)} is allowed"


def _hook_payload(session: str, call: Call) -> dict[str, object]:
    name, renames = _CLAUDE_CODE.get(call.tool, (call.tool, {}))
    tool_input = {renames.get(k, k): v for k, v in call.args.items()}
    return {"session_id": session, "tool_name": name, "tool_input": tool_input}


def e4_packaging(budget: Budget) -> EvalResult:
    result = EvalResult(
        "E4",
        "Packaging parity",
        "C1",
        f"0 differing verdicts over {budget.packaging_calls:,} calls",
    )
    rng = Rng(4)
    calls = mismatches = 0
    per_uc = max(1, budget.packaging_calls // 4)
    with tempfile.TemporaryDirectory() as tmp:
        for uc in all_usecases():
            rules_dir = Path(tmp) / uc.name / "rules"
            rules_dir.mkdir(parents=True)
            (rules_dir / "rules.dw").write_text(uc.rules_text, encoding="utf-8")
            traces = Path(tmp) / uc.name / "traces"
            argv = ["--rules", str(rules_dir), "--traces", str(traces)]
            p = pools(uc, uc.rules, rng.fork(1))
            engine = BuiltinEngine(uc.rules)
            done = 0
            session_no = 0
            while done < per_uc:
                session_no += 1
                name = f"e4-{uc.name}-{session_no}"
                history: list[Event] = []
                dict_history: list[Mapping[str, object]] = []
                for seq in range(rng.between(3, 30)):
                    spec = pick_tool(uc, rng)
                    call = normalize_call(call_for(spec, p, rng))
                    want = oracle.allows(uc.rules, history, call)
                    direct = engine.evaluate(history, call).allowed
                    via_dicts = Gate(engine).decide(
                        dict_history, {"tool": call.tool, "args": dict(call.args)}
                    )
                    via_hook = hook(argv, _hook_payload(name, call)) == 0
                    calls += 1
                    done += 1
                    if not (want == direct == via_dicts.allowed == via_hook):
                        mismatches += 1
                        result.fail(
                            f"{name} call {seq + 1} {call.tool}: oracle {want}, engine {direct}, "
                            f"dict gate {via_dicts.allowed}, hook {via_hook}"
                        )
                    res = result_for(spec, call, p, rng) if want else None
                    if want and res is not None:
                        post = {**_hook_payload(name, call), "tool_response": res}
                        hook([*argv, "--post"], post)
                    history.append(Event(name, seq, "", call, res, ALLOWED if want else DENIED))
                    dict_history.append(
                        {
                            "tool": call.tool,
                            "args": dict(call.args),
                            "result": res,
                            "verdict": "allow" if want else "deny",
                        }
                    )
    result.metrics.update({"calls": calls, "differing verdicts": mismatches})
    return result


def _percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


def e5_overhead(budget: Budget) -> EvalResult:
    result = EvalResult(
        "E5",
        "Gate overhead",
        "C1",
        "in-process decision under 10 ms at the 95th percentile (a target)",
    )
    uc = usecase("refunds")
    rng = Rng(5)
    p = pools(uc, uc.rules, rng.fork(1))
    history: list[Event] = []
    for seq in range(50):
        spec = pick_tool(uc, rng)
        call = call_for(spec, p, rng)
        history.append(Event("e5", seq, "", call, result_for(spec, call, p, rng), ALLOWED))
    gate = Gate(BuiltinEngine(uc.rules))
    timings: list[float] = []
    for _ in range(budget.overhead_calls):
        call = call_for(pick_tool(uc, rng), p, rng)
        start = time.perf_counter()
        gate.decide(history, call)
        timings.append((time.perf_counter() - start) * 1000)
    hook_ms: list[float] = []
    with tempfile.TemporaryDirectory() as tmp:
        rules_dir = Path(tmp) / "rules"
        rules_dir.mkdir()
        (rules_dir / "r.dw").write_text(uc.rules_text, encoding="utf-8")
        argv = ["--rules", str(rules_dir), "--traces", str(Path(tmp) / "traces")]
        for n in range(min(200, budget.overhead_calls)):
            call = call_for(pick_tool(uc, rng), p, rng)
            start = time.perf_counter()
            hook(argv, _hook_payload(f"e5-{n // 50}", call))
            hook_ms.append((time.perf_counter() - start) * 1000)
    p95 = _percentile(timings, 0.95)
    result.metrics.update(
        {
            "decision p50 ms (50-event history)": round(_percentile(timings, 0.5), 3),
            "decision p95 ms": round(p95, 3),
            "hook in-process p95 ms (file I/O, no process start)": round(
                _percentile(hook_ms, 0.95), 3
            ),
        }
    )
    if p95 >= 10:
        result.fail(f"decision p95 is {p95:.2f} ms, over the 10 ms target")
    result.notes.append(
        "process start-up for `greenflag hook` is not counted; "
        "agent-greenflag's own bench measures it"
    )
    return result


GATE_EVALS = {
    "E1": e1_golden,
    "E2": e2_edges,
    "E3": e3_attacks,
    "E4": e4_packaging,
    "E5": e5_overhead,
}
