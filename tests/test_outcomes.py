"""Outcome predicates use only information available at decision time."""

from pathlib import Path

import pytest

from agent_greenflag.cli import main
from agent_greenflag.gate import SessionGate, read_events, rules_from_text, write_events
from agent_greenflag.gate.mcp_proxy import _outcome, _trace_value
from agent_greenflag.model import history_at
from agent_greenflag.replay import replay_session

LOOKUP = {"tool": "lookup", "args": {"service": "api"}}
RULES = (
    "forbid done on proceed when unseen lookup where arg.service == call.service "
    'and outcome.completed == true say "wait"\n'
    "forbid success on scale when unseen lookup where arg.service == call.service "
    'and outcome.status == "succeeded" say "retry"\n'
    "forbid approved on deploy when unseen lookup where arg.service == call.service "
    'and outcome.status == "succeeded" and result.approved == true say "get approval"\n'
)


@pytest.mark.parametrize("status", ["succeeded", "failed", "cancelled", "timed_out", "unknown"])
@pytest.mark.parametrize("approved", [True, False, None])
def test_outcome_history(tmp_path: Path, status: str, approved: bool | None) -> None:
    engine = rules_from_text(RULES)
    gate = SessionGate(engine, tmp_path)

    def allowed(tool: str, service: str = "api") -> bool:
        return gate.decide("s", {"tool": tool, "args": {"service": service}}).allowed

    assert not allowed("scale")
    _, key = gate.decide_with_id("s", LOOKUP)
    assert not allowed("proceed")
    assert not allowed("scale")
    value = None if approved is None else {"approved": approved}
    gate.record_result("s", LOOKUP, value, outcome=status, invocation_id=key)
    gate = SessionGate(engine, tmp_path)
    assert allowed("proceed")
    assert allowed("scale") == (status == "succeeded")
    assert allowed("deploy") == (status == "succeeded" and approved is True)
    assert not allowed("scale", "db")
    events = read_events(tmp_path / "s.jsonl")
    assert history_at(events, 3)[1].outcome == "pending"
    assert history_at(events, 4)[1].outcome == status
    write_events(tmp_path / "copy", events)
    assert read_events(tmp_path / "copy") == events
    replay = replay_session("s", events, engine)
    assert replay.blocked_count == sum(not e.verdict.allowed for e in events)


def test_error_with_payload() -> None:
    message = {"result": {"isError": True, "structuredContent": {"approved": True}}}
    assert _trace_value(message) == {"approved": True}
    assert _outcome(message) == "failed"
    assert _outcome({"error": {"code": -1}}) == "failed"
    assert _outcome({"result": {"isError": False}}) == "succeeded"


@pytest.mark.parametrize(
    "args", [["check"], ["lint", "--deep"], ["diff", "rules", "rules", "--prove"]]
)
def test_no_lifecycle_proof(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["init", "refunds"]) == 0
    Path("rules/status.dw").write_text(
        "forbid done on refund when unseen terms_response where "
        'outcome.completed == true say "wait"'
    )
    assert main([*args, "--depth", "1"]) == 2
    output = capsys.readouterr()
    assert "outcome" in output.out + output.err
