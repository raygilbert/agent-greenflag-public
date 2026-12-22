"""Correlation survives tied clocks, interleaving, trace export and restart."""

import io
import json
from pathlib import Path

import pytest

from agent_greenflag.examples_support import CODING_RULES, REFUND_RULES
from agent_greenflag.gate import (
    ResultNotRecordedError,
    SessionGate,
    read_events,
    rules_from_text,
    write_events,
)
from agent_greenflag.gate.hook import run_hook
from agent_greenflag.replay import replay_session
from agent_greenflag.rulediff import compare
from agent_greenflag.rules import parse_rules

CALL = {"tool": "terms_response", "args": {"order": "A"}}
REFUND = {"tool": "refund", "args": {"order": "A", "amount": 20}}


@pytest.mark.parametrize("first", [0, 1])
def test_matching_across_restart(tmp_path: Path, first: int) -> None:
    engine = rules_from_text(REFUND_RULES)
    gate = SessionGate(engine, tmp_path, clock=lambda: "2026-12-22T12:00:00Z")
    handles = [gate.decide_with_id("s", CALL)[1] for _ in range(2)]
    assert all(handles)
    assert handles[0] != handles[1]
    gate.record_result("s", CALL, {"order": "A", "accepted": False}, invocation_id=handles[first])
    assert not gate.decide("s", REFUND).allowed
    restarted = SessionGate(engine, tmp_path)
    restarted.record_result(
        "s", CALL, {"order": "A", "accepted": True}, invocation_id=handles[1 - first]
    )
    assert restarted.decide("s", REFUND).allowed
    events = read_events(tmp_path / "s.jsonl")
    assert [e.invocation_id for e in events[:2]] == handles
    assert events[first].result_at == 2
    assert events[1 - first].result_at == 3
    write_events(tmp_path / "copy", events)
    assert read_events(tmp_path / "copy") == events
    assert replay_session("s", events, engine).blocked_count == 1
    rules = parse_rules(REFUND_RULES, source="rules")
    changes = compare([r for r in rules if r.rule_id != "refund-needs-terms"], rules, {"s": events})
    assert [s.seq for s in changes.sessions] == [2]


def test_no_fallback_or_repeat(tmp_path: Path) -> None:
    gate = SessionGate(rules_from_text(REFUND_RULES), tmp_path)
    assert gate.decide_with_id("s", REFUND)[1] is None
    _, handle = gate.decide_with_id("s", CALL)
    _, other = gate.decide_with_id("other", CALL)
    assert handle
    assert other
    gate.record_result("s", CALL, None, invocation_id=handle)
    assert gate.decide("s", CALL).allowed
    path = tmp_path / "s.jsonl"
    before = path.read_bytes()
    for invalid in (other, handle, "missing", ""):
        with pytest.raises(ResultNotRecordedError):
            gate.record_result("s", CALL, 123, invocation_id=invalid)
    assert path.read_bytes() == before
    gate.record_result("s", CALL, 123)


def test_hook_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    Path("rules").mkdir()
    Path("rules/coding.dw").write_text(CODING_RULES)

    def invoke(key: str, post: bool = False) -> int:
        payload: dict[str, object] = {
            "session_id": "s",
            "tool_name": "Read",
            "tool_input": {"file_path": "example"},
            "tool_use_id": key,
        }
        if post:
            payload["tool_response"] = key
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
        return run_hook(["--post"] if post else [])

    assert invoke("a") == invoke("b") == 0
    assert invoke("a") == 2
    assert invoke("c", True) == 1
    assert invoke("a", True) == 0
    assert invoke("a", True) == 1
    assert invoke("b", True) == 0
    assert [e.result for e in read_events(Path("traces/s.jsonl"))] == ["a", "b"]
