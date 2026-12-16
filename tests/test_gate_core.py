"""Gate core: fail-closed behavior, trace seq, malformed input, and the force-push table."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.examples_support import CODING_RULES, coding_gate
from agent_greenflag.gate.core import Gate
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.rules import parse_rules
from agent_greenflag.traces import read_events


class _RaisingEngine:
    def evaluate(self, history: Sequence[Event], call: Call, *, now: str | None = None) -> Verdict:
        raise RuntimeError("engine broke")


class _AllowEngine:
    def evaluate(self, history: Sequence[Event], call: Call, *, now: str | None = None) -> Verdict:
        return Verdict(allowed=True, rule_ids=(), reason="allowed by stub")


class _DenyEngine:
    def evaluate(self, history: Sequence[Event], call: Call, *, now: str | None = None) -> Verdict:
        return Verdict(allowed=False, rule_ids=("stub-rule",), reason="denied by rule stub-rule")


def _bash(command: str) -> dict[str, Any]:
    return {"tool": "bash", "args": {"command": command}}


def _unwritable(tmp_path: Path) -> Path:
    # The parent directory does not exist, so opening the trace for append fails.
    return tmp_path / "missing-dir" / "trace.jsonl"


def test_an_engine_error_is_denied_with_the_exception_type() -> None:
    verdict = Gate(_RaisingEngine()).decide([], {"tool": "bash", "args": {}})
    assert verdict.reason == "denied: gate error: RuntimeError"


def test_a_trace_write_error_turns_an_allow_into_a_deny(tmp_path: Path) -> None:
    gate = Gate(_AllowEngine(), trace_path=_unwritable(tmp_path))
    assert gate.decide([], {"tool": "bash", "args": {}}).reason == (
        "denied: gate error: FileNotFoundError"
    )


def test_a_trace_write_error_keeps_the_deny_the_engine_computed(tmp_path: Path) -> None:
    gate = Gate(_DenyEngine(), trace_path=_unwritable(tmp_path))
    assert gate.decide([], {"tool": "bash", "args": {}}).rule_ids == ("stub-rule",)


def test_unserializable_args_are_denied_rather_than_allowed(tmp_path: Path) -> None:
    gate = Gate(_AllowEngine(), trace_path=tmp_path / "trace.jsonl")
    verdict = gate.decide([], Call(tool="bash", args={"blob": object()}))
    assert verdict.reason == "denied: gate error: TypeError"


def test_an_explicit_lower_seq_does_not_move_the_counter_back(tmp_path: Path) -> None:
    trace = tmp_path / "trace.jsonl"
    gate = Gate(_AllowEngine(), trace_path=trace)
    gate.decide([], {"tool": "a", "args": {}}, seq=5)
    gate.decide([], {"tool": "b", "args": {}}, seq=2)
    gate.decide([], {"tool": "c", "args": {}})
    assert read_events(trace)[-1].seq == 6


def test_a_malformed_history_entry_is_denied_and_traced(tmp_path: Path) -> None:
    trace = tmp_path / "trace.jsonl"
    gate = Gate(_AllowEngine(), trace_path=trace)
    bad_history: list[Any] = ["not a call"]
    verdict = gate.decide(bad_history, {"tool": "bash", "args": {}})
    assert (verdict.allowed, read_events(trace)[0].verdict.allowed) == (False, False)


def test_a_malformed_call_is_denied_and_not_traced(tmp_path: Path) -> None:
    trace = tmp_path / "trace.jsonl"
    Gate(_AllowEngine(), trace_path=trace).decide([], {"tool": "", "args": {}})
    assert not trace.exists()


def test_an_allowed_and_a_denied_call_round_trip_through_the_trace(tmp_path: Path) -> None:
    trace = tmp_path / "trace.jsonl"
    gate = Gate(BuiltinEngine(parse_rules(CODING_RULES, source="coding")), trace_path=trace)
    gate.decide([], _bash("git push --force origin feature-x"))
    gate.decide([], _bash("git push --force origin main"))
    assert [event.verdict.allowed for event in read_events(trace)] == [True, False]


@pytest.mark.parametrize(
    ("command", "rule_id"),
    [
        ("git push --force origin main", "no-force-push-main"),
        ("git push origin --force main", "no-force-push-main"),
        ("git push origin -f main", "no-force-push-main-short-flag"),
        ("git push --force origin main 2>&1", "no-force-push-main"),
        ("git push --force-with-lease origin main", "no-force-push-main"),
        ("git push origin main --force", "no-force-push-main"),
        ("git push origin +main", "no-force-push-main-plus-refspec"),
    ],
)
def test_a_force_push_to_main_is_denied_by_one_rule(command: str, rule_id: str) -> None:
    assert coding_gate().decide([], _bash(command)).rule_ids == (rule_id,)


def test_a_refspec_that_names_main_twice_fires_both_its_rules() -> None:
    verdict = coding_gate().decide([], _bash("git push --force origin main:main"))
    assert verdict.allowed is False
    assert verdict.rule_ids == ("no-force-push-main", "no-force-push-main-colon-refspec")


@pytest.mark.parametrize(
    "command",
    ["git push --force origin feature-x", "git push origin main"],
)
def test_a_push_that_is_not_a_force_push_to_main_is_allowed(command: str) -> None:
    assert coding_gate().decide([], _bash(command)).allowed is True
