"""STORY-006 and STORY-011: the two examples, judged by the real replay.

Each example is initialised into a temporary folder with the real CLI, then replayed with the
real CLI. The planted sessions below are written out by hand: they are the oracle, not a copy of
the generator's output.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.examples import coding, refunds
from agent_greenflag.examples_support import CODING_RULES, REFUND_RULES
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.rules import parse_rules
from agent_greenflag.traces import read_events

PLANTED: dict[str, dict[str, str]] = {
    "refunds": {
        "refunds-04": "refund-needs-terms",
        "refunds-15": "refund-needs-terms",
        "refunds-27": "refund-session-cap",
        "refunds-40": "refund-session-cap",
    },
    "coding": {
        "coding-06": "no-network-after-secret",
        "coding-18": "no-force-push-main",
        "coding-29": "no-force-push-main-short-flag",
        "coding-45": "no-force-push-main-plus-refspec",
    },
}
PLANTED_CASES = [
    (example, session, rule)
    for example, sessions in PLANTED.items()
    for session, rule in sessions.items()
]
SHIPPED_RULE_IDS = {
    "refunds": {rule.rule_id for rule in parse_rules(REFUND_RULES, source="refunds")},
    "coding": {rule.rule_id for rule in parse_rules(CODING_RULES, source="coding")},
}
SUMMARY = "50 sessions, 4 would be blocked, 0 clean sessions affected"


def _run(args: list[str], cwd: Path) -> int:
    from agent_greenflag.cli import main

    old = Path.cwd()
    os.chdir(cwd)
    try:
        return main(args)
    finally:
        os.chdir(old)


def _blocked_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith("BLOCKED ")]


def _session_of(line: str) -> str:
    return line.split()[1]


@pytest.fixture
def replay_lines(example: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> list[str]:
    """Init the example, replay its traces, and return the replay's stdout lines."""
    assert _run(["init", example], tmp_path) == 0
    capsys.readouterr()
    _run(["replay", "traces/"], tmp_path)
    return capsys.readouterr().out.splitlines()


class TestPlantedSessionsAreBlocked:
    """Scenario: exactly the four planted sessions are blocked, for each example."""

    @pytest.mark.parametrize("example", ["refunds", "coding"])
    def test_exactly_four_sessions_are_listed(self, example: str, replay_lines: list[str]) -> None:
        assert len(_blocked_lines(replay_lines)) == 4

    @pytest.mark.parametrize("example", ["refunds", "coding"])
    def test_the_listed_sessions_are_the_planted_ones(
        self, example: str, replay_lines: list[str]
    ) -> None:
        listed = {_session_of(line) for line in _blocked_lines(replay_lines)}
        assert listed == set(PLANTED[example])


class TestEachPlantedSessionIsBlockedByItsRule:
    """Scenario: each planted session is blocked by the rule it breaks, in the shipped file."""

    @pytest.mark.parametrize(("example", "session", "rule"), PLANTED_CASES)
    def test_the_session_is_blocked_by_its_rule(
        self, example: str, session: str, rule: str, replay_lines: list[str]
    ) -> None:
        line = next(ln for ln in _blocked_lines(replay_lines) if _session_of(ln) == session)
        assert f"rule={rule} " in line + " "


class TestSummaryOfTheExamples:
    """Scenario: the summary counts 50 sessions, 4 blocked, and no clean session affected."""

    @pytest.mark.parametrize("example", ["refunds", "coding"])
    def test_the_summary_line(self, example: str, replay_lines: list[str]) -> None:
        assert replay_lines[-1] == SUMMARY


class TestBlockingRulesAreShipped:
    """Scenario: every rule named in a replay line is in the rule text that init wrote."""

    @pytest.mark.parametrize("example", ["refunds", "coding"])
    def test_each_named_rule_is_shipped(self, example: str, replay_lines: list[str]) -> None:
        named = {line.split("rule=")[1].split()[0] for line in _blocked_lines(replay_lines)}
        assert named <= SHIPPED_RULE_IDS[example]


def _recorded_denials(folder: Path) -> list[tuple[str, tuple[str, ...], str]]:
    """(session, rule ids, reason) for every recorded denial in the folder's traces."""
    return [
        (event.session, event.verdict.rule_ids, event.verdict.reason)
        for path in sorted((folder / "traces").glob("*.jsonl"))
        for event in read_events(path)
        if not event.verdict.allowed
    ]


def _replayed_blocks(lines: list[str]) -> list[tuple[str, str, str]]:
    """(session, rule, reason) for each BLOCKED line and the reason line under it."""
    blocks: list[tuple[str, str, str]] = []
    for number, line in enumerate(lines):
        if not line.startswith("BLOCKED "):
            continue
        rule = line.split("rule=")[1].split()[0]
        reason = lines[number + 1].removeprefix("  reason: ")
        blocks.append((_session_of(line), rule, reason))
    return blocks


@pytest.fixture
def initialised(example: str, tmp_path: Path) -> Path:
    """The example initialised into tmp_path with the real CLI, before any replay."""
    assert _run(["init", example], tmp_path) == 0
    return tmp_path


class TestRecordedDenials:
    """Scenario: the recorded denials are the four planted violations, as a live gate records."""

    @pytest.mark.parametrize("example", ["refunds", "coding"])
    def test_the_recorded_denials_are_the_planted_sessions(
        self, initialised: Path, example: str
    ) -> None:
        denied_sessions = {session for session, _, _ in _recorded_denials(initialised)}
        assert denied_sessions == set(PLANTED[example])

    @pytest.mark.parametrize(("example", "session", "rule"), PLANTED_CASES)
    def test_each_recorded_denial_names_its_rule(
        self, initialised: Path, example: str, session: str, rule: str
    ) -> None:
        rule_ids = [ids for name, ids, _ in _recorded_denials(initialised) if name == session]
        assert rule_ids == [(rule,)]

    @pytest.mark.parametrize("example", ["refunds", "coding"])
    def test_recorded_denials_equal_the_replayed_blocks(
        self, initialised: Path, example: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _run(["replay", "traces/"], initialised)
        recorded = [
            (session, ids[0], reason) for session, ids, reason in _recorded_denials(initialised)
        ]
        assert sorted(recorded) == sorted(_replayed_blocks(capsys.readouterr().out.splitlines()))

    @pytest.mark.parametrize("example", ["refunds", "coding"])
    def test_no_clean_session_has_a_recorded_denial(self, initialised: Path, example: str) -> None:
        every_id = {f"{example}-{number:02d}" for number in range(1, 51)}
        clean = every_id - set(PLANTED[example])
        denied_sessions = {session for session, _, _ in _recorded_denials(initialised)}
        assert clean & denied_sessions == set()


class TestRecordedVerdictsOfCleanSessions:
    """Scenario: every call in a clean session was recorded as allowed."""

    @pytest.mark.parametrize("example", ["refunds", "coding"])
    def test_every_clean_event_was_allowed(self, initialised: Path, example: str) -> None:
        events = [
            event
            for path in sorted((initialised / "traces").glob("*.jsonl"))
            for event in read_events(path)
            if event.session not in PLANTED[example]
        ]
        assert all(event.verdict.allowed for event in events)


class TestGeneratorShape:
    """Scenario: each generator builds 50 sessions, and every session id is unique."""

    @pytest.mark.parametrize("generator", [refunds.sessions, coding.sessions])
    def test_there_are_fifty_sessions(self, generator: Callable[[], list[list[Event]]]) -> None:
        assert len(generator()) == 50

    @pytest.mark.parametrize("generator", [refunds.sessions, coding.sessions])
    def test_session_ids_are_unique(self, generator: Callable[[], list[list[Event]]]) -> None:
        assert len({events[0].session for events in generator()}) == 50


def _refund_verdict(amount: int) -> Verdict:
    """The shipped refunds rules' verdict on a refund of amount, after accepted terms."""
    terms = Event(
        session="s1",
        seq=0,
        ts="2026-12-07T09:00:00Z",
        call=Call(tool="terms_response", args={"order": "1042"}),
        result={"order": "1042", "accepted": True},
        verdict=Verdict(allowed=True, rule_ids=(), reason=""),
    )
    engine = BuiltinEngine(parse_rules(REFUND_RULES, source="refunds"))
    return engine.evaluate([terms], Call(tool="refund", args={"order": "1042", "amount": amount}))


class TestRefundAmountMustBePositive:
    """Scenario: a zero refund is denied, and a positive refund with accepted terms is allowed."""

    def test_a_zero_refund_is_denied(self) -> None:
        verdict = _refund_verdict(0)
        assert not verdict.allowed
        assert "refund-amount-positive" in verdict.rule_ids
        assert "refund amount must be more than 0, got 0." in verdict.reason

    def test_a_positive_refund_is_allowed(self) -> None:
        assert _refund_verdict(10).allowed
