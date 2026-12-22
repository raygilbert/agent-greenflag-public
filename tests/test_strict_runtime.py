"""Integration checks for strict runtime, delayed outcomes and invocation IDs."""

import io
import json
from pathlib import Path

import pytest

from agent_greenflag.cli import main
from agent_greenflag.gate import ResultNotRecordedError, SessionGate, load_rules, read_events
from agent_greenflag.learn.verify import _check_replay, _Findings
from agent_greenflag.model import history_at
from agent_greenflag.prove.strict import load_strict
from agent_greenflag.prove.tool_model import ToolModelError
from agent_greenflag.replay import replay_session
from agent_greenflag.rulediff import compare
from agent_greenflag.testing import FakeMcpHarness
from agent_greenflag.workspace import load_rule_set

TERMS = {"tool": "terms_response", "args": {"order": "A"}}
ACCEPTED = {"order": "A", "accepted": True}
REFUND = {"tool": "refund", "args": {"order": "A", "amount": 50}}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    assert main(["init", "refunds"]) == 0
    return tmp_path


def _gate() -> SessionGate:
    return SessionGate(
        load_strict("rules", "tools.yaml"), "runs", clock=lambda: "2026-01-01T00:00:00Z"
    )


def test_strict_is_opt_in(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    call = {"tool": "terms_response", "args": {"order": 123}}
    assert SessionGate(load_rules("rules"), "legacy").decide("s", call).allowed
    gate = _gate()
    verdict = gate.decide("s", call)
    assert not verdict.allowed
    assert "call.order" in verdict.reason
    assert gate.decide("s", TERMS).allowed
    assert main(["check", "--identity"]) == 0
    events = read_events(project / "runs/s.jsonl")
    assert events[0].identity.startswith("policy=")
    assert events[0].identity in capsys.readouterr().out
    assert replay_session("s", events, load_rules("rules")).blocked_count == 1


@pytest.mark.parametrize(
    "call",
    [
        {"tool": "missing", "args": {}},
        {"tool": "terms_response", "args": {}},
        {"tool": "terms_response", "args": {"order": "A", "extra": 1}},
        {"tool": "refund", "args": {"order": "A", "amount": True}},
        {"tool": "refund", "args": {"order": "A", "amount": 5.0}},
    ],
)
def test_invalid_calls(project: Path, call: dict[str, object]) -> None:
    assert not _gate().decide("s", call).allowed


def test_nested(project: Path) -> None:
    with Path("tools.yaml").open("a") as out:
        out.write("  - name: inspect\n    args: {info.price: number}\n")
    gate = _gate()
    nested = {"info": {"price": 3.5}}
    assert gate.decide("s", {"tool": "inspect", "args": nested}).allowed
    for args in ({"info.price": True}, {"info.price": 2, **nested}, {"info": {"price": "3.5"}}):
        assert not gate.decide("s", {"tool": "inspect", "args": args}).allowed


@pytest.mark.parametrize(
    "result",
    [None, {"order": "A"}, {"order": "A", "accepted": 1}, {"order": "B", "accepted": True}],
)
def test_invalid_result_cannot_authorize(project: Path, result: object) -> None:
    gate = _gate()
    assert gate.decide("s", TERMS).allowed
    with pytest.raises(ResultNotRecordedError, match="completion recorded"):
        gate.record_result("s", TERMS, result)
    assert not _gate().decide("s", REFUND).allowed
    events = read_events(project / "runs/s.jsonl")
    assert events[0].validation == "invalid"
    assert events[0].result is None
    assert events[0].outcome == "succeeded"
    assert replay_session("s", events, load_rules("rules")).blocked_count == 1


@pytest.mark.parametrize("first", [0, 1])
def test_combined(project: Path, first: int) -> None:
    Path("rules/success.dw").write_text(
        'forbid success on refund when unseen terms_response where outcome.status == "succeeded" '
        'and result.order == call.order and result.accepted == true say "approval required"'
    )
    gate = _gate()
    keys = [gate.decide_with_id("s", TERMS)[1] for _ in range(2)]
    gate.record_result("s", TERMS, ACCEPTED, invocation_id=keys[first], outcome="failed")
    assert not gate.decide("s", REFUND).allowed
    _gate().record_result("s", TERMS, ACCEPTED, invocation_id=keys[1 - first])
    assert gate.decide("s", REFUND).allowed
    assert not gate.decide("s", {"tool": "refund", "args": {"order": "B", "amount": 1}}).allowed
    events = read_events(project / "runs/s.jsonl")
    pending = history_at(events, 2)[1 - first]
    assert pending.outcome == "pending"
    assert pending.validation == "unchecked"
    assert pending.result is None
    assert events[first].validation == "invalid"
    assert events[1 - first].validation == "valid"
    assert replay_session("s", events, load_rules("rules")).blocked_count == 2
    rules = load_rule_set(Path("rules"))
    changes = compare([], rules, {"s": events})
    assert [s.seq for s in changes.sessions] == [2]
    findings = _Findings()
    _check_replay([], rules, [events], frozenset({"s"}), findings)
    assert [s.seq for s in findings.replay.newly_blocked] == [2]


@pytest.mark.parametrize("model", [True, False])
def test_drift(project: Path, model: bool) -> None:
    assert _gate().decide("s", TERMS).allowed
    if model:
        with Path("tools.yaml").open("a") as out:
            out.write("  - name: extra\n    args: {}\n")
    else:
        Path("rules/stop.dw").write_text('forbid stop on refund say "disabled"')
    assert "changed" in _gate().decide("s", TERMS).reason
    with pytest.raises(ResultNotRecordedError, match="changed"):
        _gate().record_result("s", TERMS, ACCEPTED)
    assert _gate().decide("fresh", TERMS).allowed


def test_hook(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def send(order: object, post: bool = False) -> int:
        obj = {"session_id": "h", "tool_name": "terms_response", "tool_input": {"order": order}}
        if post:
            obj["tool_response"] = {"order": "B", "accepted": True}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(obj)))
        return main(["hook", "--strict", "tools.yaml", *(["--post"] if post else [])])

    assert send(1) == 2
    assert send("A") == 0
    assert send("A", True) == 1
    assert read_events(Path("traces/h.jsonl"))[-1].validation == "invalid"


def test_invalid_config(project: Path) -> None:
    assert main(["hook", "--strict", "missing.yaml"]) == 2
    assert main(["serve", "--strict", "missing.yaml", "--", "cat"]) == 2
    Path("tools.yaml").write_text(
        Path("tools.yaml").read_text().replace("result.order == call.order", "result.order INVALID")
    )
    with pytest.raises(ToolModelError):
        _gate()


def test_mcp(project: Path) -> None:
    Path("tools.yaml").write_text("""
schema_version: 2
tools:
  - name: refund
    args: {order: integer, amount: integer}
  - name: terms_response
    args: {order: integer, accepted: boolean}
    result: {order: integer, accepted: boolean}
    ensures: ["result.accepted == true"]
""")
    with FakeMcpHarness(project, example="refunds", strict=True) as proxy:
        assert proxy.call("terms_response", {"order": "A", "accepted": True}).is_error
        assert proxy.call("unknown", {}).is_error
        assert not proxy.upstream_log.exists()
        assert proxy.call("terms_response", {"order": 1, "accepted": False}).is_error
        assert proxy.call("refund", {"order": 1, "amount": 1}).is_error
        assert not proxy.call("terms_response", {"order": 1, "accepted": True}).is_error
        assert not proxy.call("refund", {"order": 1, "amount": 1}).is_error
        assert len(proxy.upstream_log.read_text().splitlines()) == 3


def test_input_parity(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with Path("tools.yaml").open("a") as out:
        out.write("  - name: inspect\n    args: {info.price: number}\n")
    cases: list[tuple[str, dict[str, object]]] = [
        ("unknown", {}),
        ("terms_response", {}),
        ("terms_response", {"order": 123}),
        ("inspect", {"info": {"price": "3.5"}}),
        ("inspect", {"info": {"price": 3}, "info.price": 2}),
    ]
    gate = _gate()
    with FakeMcpHarness(project, example="refunds", strict=True) as proxy:
        for tool, args in cases:
            assert not gate.decide("library", {"tool": tool, "args": args}).allowed
            obj = {"session_id": "hook", "tool_name": tool, "tool_input": args}
            monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(obj)))
            assert main(["hook", "--strict", "tools.yaml"]) == 2
            assert proxy.call(tool, args).is_error
        assert not proxy.upstream_log.exists()
    library = read_events(Path("runs/library.jsonl"))
    hooks = read_events(Path("traces/hook.jsonl"))
    assert [e.verdict.reason for e in hooks] == [e.verdict.reason for e in library]
