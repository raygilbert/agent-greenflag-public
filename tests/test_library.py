"""The gate as a Python library (agent_greenflag.gate): the stable names and how they behave."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import agent_greenflag.gate as gate_api
from agent_greenflag.examples.rules import CODING_RULES, REFUND_RULES
from agent_greenflag.gate import (
    Gate,
    ResultNotRecordedError,
    RuleLoadError,
    SessionGate,
    Verdict,
    load_rules,
    rules_from_text,
)
from agent_greenflag.traces import read_events

STABLE_NAMES = {
    "Call",
    "Event",
    "Gate",
    "GateInputError",
    "ResultNotRecordedError",
    "RuleEngine",
    "RuleLoadError",
    "SessionGate",
    "TraceFormatError",
    "Verdict",
    "load_rules",
    "read_events",
    "rules_from_text",
    "write_events",
}

TERMS = {"tool": "terms_response", "args": {"order": "A1"}}
REFUND = {"tool": "refund", "args": {"order": "A1", "amount": 20}}


def _fixed_clock() -> str:
    return "2026-12-16T12:00:00+00:00"


class TestStableNames:
    def test_the_stable_names_are_exactly_these(self) -> None:
        # Adding or removing a stable name is a deliberate act: change this set on purpose.
        assert set(gate_api.__all__) == STABLE_NAMES

    def test_every_stable_name_resolves(self) -> None:
        for name in gate_api.__all__:
            assert getattr(gate_api, name) is not None

    def test_importing_the_gate_loads_neither_z3_nor_yaml(self) -> None:
        code = "import sys, agent_greenflag.gate; print('z3' in sys.modules, 'yaml' in sys.modules)"
        out = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        ).stdout
        assert out.strip() == "False False"

    def test_the_package_ships_its_type_information(self) -> None:
        assert (Path(gate_api.__file__).parent.parent / "py.typed").is_file()


class TestLoadingRules:
    def test_rules_from_text_decide_a_call(self) -> None:
        gate = Gate(rules_from_text(REFUND_RULES))
        verdict = gate.decide([], REFUND)
        assert not verdict.allowed
        assert verdict.rule_ids == ("refund-needs-terms",)

    def test_rules_load_from_a_folder(self, tmp_path: Path) -> None:
        (tmp_path / "refunds.dw").write_text(REFUND_RULES, encoding="utf-8")
        gate = Gate(load_rules(str(tmp_path)))
        assert not gate.decide([], REFUND).allowed

    def test_text_that_does_not_parse_is_refused(self) -> None:
        with pytest.raises(RuleLoadError, match="cannot load rules"):
            rules_from_text("forbid nothing-here on")

    def test_text_with_no_rules_is_refused(self) -> None:
        with pytest.raises(RuleLoadError, match="no rules defined"):
            rules_from_text("\n")

    def test_a_missing_folder_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(RuleLoadError):
            load_rules(tmp_path / "missing")


class TestCallerKeepsHistory:
    def test_history_from_the_caller_is_looked_back_on(self) -> None:
        gate = Gate(rules_from_text(CODING_RULES))
        history = [{"tool": "read", "args": {"path": ".env"}, "verdict": "allow"}]
        verdict = gate.decide(history, {"tool": "web_fetch", "args": {"url": "https://x.test"}})
        assert not verdict.allowed
        assert verdict.rule_ids == ("no-network-after-secret",)

    def test_a_malformed_call_is_denied_not_raised(self) -> None:
        verdict = Gate(rules_from_text(CODING_RULES)).decide([], {"args": {}})
        assert not verdict.allowed
        assert verdict.reason.startswith("denied: malformed input")


class TestSessionGate:
    def test_each_decision_is_traced_where_replay_reads_it(self, tmp_path: Path) -> None:
        gate = SessionGate(rules_from_text(REFUND_RULES), tmp_path, clock=_fixed_clock)
        verdict = gate.decide("s1", REFUND)
        assert not verdict.allowed
        events = read_events(tmp_path / "s1.jsonl")
        assert [(e.seq, e.call.tool, e.verdict.allowed, e.ts) for e in events] == [
            (0, "refund", False, _fixed_clock())
        ]

    def test_a_recorded_result_lets_a_later_call_through(self, tmp_path: Path) -> None:
        gate = SessionGate(rules_from_text(REFUND_RULES), tmp_path)
        assert gate.decide("s1", TERMS).allowed
        assert not gate.decide("s1", REFUND).allowed
        gate.record_result("s1", TERMS, {"order": "A1", "accepted": True})
        assert gate.decide("s1", REFUND).allowed

    def test_sessions_do_not_see_each_other(self, tmp_path: Path) -> None:
        gate = SessionGate(rules_from_text(REFUND_RULES), tmp_path)
        gate.decide("s1", TERMS)
        gate.record_result("s1", TERMS, {"order": "A1", "accepted": True})
        assert gate.decide("s1", REFUND).allowed
        assert not gate.decide("s2", REFUND).allowed

    def test_a_result_with_no_decision_waiting_is_refused(self, tmp_path: Path) -> None:
        gate = SessionGate(rules_from_text(REFUND_RULES), tmp_path)
        with pytest.raises(ResultNotRecordedError, match="awaits a result"):
            gate.record_result("s1", TERMS, {"accepted": True})

    def test_a_denied_call_takes_no_result(self, tmp_path: Path) -> None:
        gate = SessionGate(rules_from_text(REFUND_RULES), tmp_path)
        gate.decide("s1", REFUND)
        with pytest.raises(ResultNotRecordedError):
            gate.record_result("s1", REFUND, {"ok": True})

    def test_an_unsafe_session_id_is_denied(self, tmp_path: Path) -> None:
        verdict = SessionGate(rules_from_text(REFUND_RULES), tmp_path).decide("../x", TERMS)
        assert verdict == Verdict(
            allowed=False,
            rule_ids=(),
            reason="denied: session_id must be 1 to 64 letters, digits, '_' or '-'",
        )
        assert list(tmp_path.iterdir()) == []

    def test_an_unreadable_trace_denies(self, tmp_path: Path) -> None:
        (tmp_path / "s1.jsonl").write_text("not json\n", encoding="utf-8")
        verdict = SessionGate(rules_from_text(REFUND_RULES), tmp_path).decide("s1", TERMS)
        assert not verdict.allowed
        assert verdict.reason.startswith("denied: cannot read trace")

    def test_an_engine_error_denies(self, tmp_path: Path) -> None:
        class Broken:
            def evaluate(self, history: object, call: object, *, now: object = None) -> Verdict:
                raise RuntimeError("boom")

        verdict = SessionGate(Broken(), tmp_path).decide("s1", TERMS)
        assert verdict.reason == "denied: gate error: RuntimeError"

    def test_the_trace_is_plain_json_lines(self, tmp_path: Path) -> None:
        gate = SessionGate(rules_from_text(REFUND_RULES), tmp_path)
        gate.decide("s1", TERMS)
        gate.record_result("s1", TERMS, {"order": "A1", "accepted": True})
        lines = (tmp_path / "s1.jsonl").read_text(encoding="utf-8").splitlines()
        decision, result = (json.loads(line) for line in lines)
        assert decision["kind"] == "decision"
        assert decision["result"] is None
        assert result["kind"] == "result"
        assert result["seq"] == decision["seq"]
        assert result["result"] == {"order": "A1", "accepted": True}


def test_the_python_agent_example_runs_as_described(tmp_path: Path) -> None:
    example = Path(__file__).resolve().parent.parent / "examples" / "python_agent.py"
    namespace: dict[str, object] = {"__name__": "python_agent_example"}
    exec(compile(example.read_text(encoding="utf-8"), str(example), "exec"), namespace)
    run = namespace["run"]
    assert callable(run)
    lines = run(str(tmp_path))
    assert [line.split()[0] for line in lines] == ["ALLOW", "DENY", "ALLOW", "ALLOW", "DENY"]
    assert "propose-needs-read" in lines[1]
    assert "propose-cap" in lines[4]
    assert len(read_events(tmp_path / "demo.jsonl")) == 5


class TestSessionGateTimeWindows:
    """A windowed rule counts only recent calls: the gate stamps each call with its clock."""

    RULES = (
        "version 2\n"
        "forbid propose-cap on propose when count propose where arg.circle == call.circle "
        ">= 2 within 1h\n"
    )

    def test_the_cap_resets_after_the_window(self, tmp_path: Path) -> None:
        times = iter(
            [
                "2026-12-16T09:00:00Z",
                "2026-12-16T09:30:00Z",
                "2026-12-16T09:45:00Z",
                "2026-12-16T10:31:00Z",
            ]
        )
        gate = SessionGate(rules_from_text(self.RULES), tmp_path, clock=lambda: next(times))
        call = {"tool": "propose", "args": {"circle": "mom"}}
        verdicts = [gate.decide("s1", call).allowed for _ in range(4)]
        assert verdicts == [True, True, False, True]
