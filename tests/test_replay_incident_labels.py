"""Replay treats sessions labelled incident in interventions.jsonl as not clean.

Entry point: agent_greenflag.cli.main, run from the workspace folder like the console script.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_greenflag.cli import main
from agent_greenflag.examples_support import REFUND_RULES
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.traces import write_events

TS = "2026-12-03T09:00:00Z"
LABEL = '{"schema_version": 1, "session": "s1", "kind": "incident"}\n'


def _event(session: str, seq: int, tool: str, args: dict[str, object]) -> Event:
    return Event(
        session=session,
        seq=seq,
        ts=TS,
        call=Call(tool=tool, args=args),
        result={"ok": True},
        verdict=Verdict(allowed=True, rule_ids=(), reason=""),
    )


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """One session, s1, that the refund rules block and that was recorded as allowed."""
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules" / "refunds.dw").write_text(REFUND_RULES + "\n")
    (tmp_path / "traces").mkdir()
    events = [
        _event("s1", 0, "terms_response", {"order": "1042"}),
        _event("s1", 1, "refund", {"order": "1042", "amount": 150}),
    ]
    write_events(tmp_path / "traces" / "s1.jsonl", events)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _replay(capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    code = main(["replay", "traces/", "--rules", "rules/"])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


class TestAnUnlabelledBlockedSessionIsClean:
    """Scenario: no interventions.jsonl, so replay is unchanged."""

    def test_the_session_counts_as_a_clean_session_affected(
        self, workspace: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert _replay(capsys)[1].splitlines()[-1].endswith("1 clean session affected")


class TestALabelledIncidentIsNotClean:
    """Scenario: interventions.jsonl labels s1 an incident."""

    def test_the_summary_counts_no_clean_session_affected(
        self, workspace: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (workspace / "interventions.jsonl").write_text(LABEL)
        assert _replay(capsys)[1].splitlines()[-1].endswith("0 clean sessions affected")

    def test_the_session_is_still_blocked(
        self, workspace: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (workspace / "interventions.jsonl").write_text(LABEL)
        assert _replay(capsys)[0] == 1


class TestAMalformedLabelFileFailsClosed:
    """Scenario (sad path): interventions.jsonl is not valid."""

    def test_the_exit_code_is_two(
        self, workspace: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (workspace / "interventions.jsonl").write_text("not json\n")
        assert _replay(capsys)[0] == 2

    def test_the_error_names_the_file_and_line(
        self, workspace: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (workspace / "interventions.jsonl").write_text("not json\n")
        assert "interventions.jsonl:1" in _replay(capsys)[2]


class TestReplayChecksItsArgumentsBeforeTheLabels:
    """Scenario (sad path): a bad invocation and a malformed interventions.jsonl together."""

    def test_a_missing_traces_folder_is_reported_first(
        self, workspace: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (workspace / "interventions.jsonl").write_text("not json\n")
        main(["replay", "nope/", "--rules", "rules/"])
        assert "traces folder not found" in capsys.readouterr().err

    def test_a_bad_flag_is_a_usage_error(
        self, workspace: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (workspace / "interventions.jsonl").write_text("not json\n")
        with pytest.raises(SystemExit):
            main(["replay", "--bogus"])
        assert "usage:" in capsys.readouterr().err


class TestAReversedLabelIsNotAnIncident:
    """Scenario: interventions.jsonl labels s1 reversed, not incident."""

    def test_the_session_still_counts_as_clean_affected(
        self, workspace: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (workspace / "interventions.jsonl").write_text(LABEL.replace("incident", "reversed"))
        assert _replay(capsys)[1].splitlines()[-1].endswith("1 clean session affected")
