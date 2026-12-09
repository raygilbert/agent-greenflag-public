"""STORY-003 (T9): greenflag replay, unit and subprocess checks.

Fixtures write rules and traces directly (no `init`, which is T11). The rules are the refund
example's text. Each session opens with an accepted terms_response for order 1042, so the
refund-needs-terms rule passes and only the session cap (refunds over 200 in total) can fire.
Refund events therefore start at seq 1 and a blocked refund is reported at seq 2 or later.
"""

from __future__ import annotations

import dataclasses
import subprocess
import sys
from pathlib import Path

import pytest

from agent_greenflag import replay as replay_module
from agent_greenflag.examples_support import REFUND_RULES
from agent_greenflag.model import IMPORTED_REASON, Call, Event, Verdict
from agent_greenflag.replay import (
    ALLOWED_EXIT,
    BLOCKED_EXIT,
    ERROR_EXIT,
    format_blocked,
    format_summary,
    replay_folder,
    run_replay,
)
from agent_greenflag.traces import write_events

TS = "2026-12-03T09:00:00Z"
ALLOWED = Verdict(allowed=True, rule_ids=(), reason="ok")
TOO_STRICT_RULE = (
    '\nforbid too-strict on refund when call.amount > 0 say "every refund is too strict."\n'
)


def _terms(session: str) -> Event:
    return Event(
        session=session,
        seq=0,
        ts=TS,
        call=Call(tool="terms_response", args={"order": "1042"}),
        result={"order": "1042", "accepted": True},
        verdict=ALLOWED,
    )


def _refund(session: str, seq: int, amount: int, recorded_allowed: bool = True) -> Event:
    verdict = ALLOWED if recorded_allowed else Verdict(False, (), "recorded denial")
    return Event(
        session=session,
        seq=seq,
        ts=TS,
        call=Call(tool="refund", args={"order": "1042", "amount": amount}),
        result={"ok": True},
        verdict=verdict,
    )


def _session(folder: Path, session: str, amounts: list[int], recorded: bool = True) -> None:
    events = [_terms(session)]
    events += [_refund(session, seq, amount, recorded) for seq, amount in enumerate(amounts, 1)]
    write_events(folder / "traces" / f"{session}.jsonl", events)


def _replay(project: Path) -> tuple[object, ...]:
    return replay_folder(str(project / "traces"), str(project / "rules")).sessions


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules" / "refunds.dw").write_text(REFUND_RULES + "\n")
    (tmp_path / "traces").mkdir()
    return tmp_path


def _cli_traces(project: Path) -> list[str]:
    return [str(project / "traces"), "--rules", str(project / "rules")]


class TestSessionsAreJudgedByReplay:
    """Scenario: each session is replayed in order against the current rules."""

    def test_a_session_under_the_cap_is_not_blocked(self, project: Path) -> None:
        _session(project, "s1", [50, 60])
        assert replay_folder(*_cli_pair(project)).blocked == ()

    def test_a_session_over_the_cap_is_blocked(self, project: Path) -> None:
        _session(project, "s1", [150, 100])
        assert [s.session for s in replay_folder(*_cli_pair(project)).blocked] == ["s1"]

    def test_the_first_blocked_event_is_reported(self, project: Path) -> None:
        _session(project, "s1", [150, 100, 100])
        assert _seq_of_first_block(project) == 2

    def test_every_blocked_event_is_counted(self, project: Path) -> None:
        _session(project, "s1", [150, 100, 100])
        assert replay_folder(*_cli_pair(project)).blocked[0].blocked_count == 2

    def test_a_denied_call_is_not_part_of_the_look_back(self, project: Path) -> None:
        _session(project, "s1", [150, 100, 40])
        assert replay_folder(*_cli_pair(project)).blocked[0].blocked_count == 1

    def test_a_recorded_allow_does_not_stop_a_replayed_block(self, project: Path) -> None:
        _session(project, "s1", [150, 100], recorded=True)
        assert _recorded_of_first_block(project) is True

    def test_a_recorded_denial_does_not_block_a_replayed_clean_session(self, project: Path) -> None:
        _session(project, "s1", [50, 60], recorded=False)
        assert replay_folder(*_cli_pair(project)).blocked == ()


def _cli_pair(project: Path) -> tuple[str, str]:
    return str(project / "traces"), str(project / "rules")


def _seq_of_first_block(project: Path) -> int | None:
    first = replay_folder(*_cli_pair(project)).blocked[0].first_block
    return None if first is None else first.seq


def _recorded_of_first_block(project: Path) -> bool | None:
    first = replay_folder(*_cli_pair(project)).blocked[0].first_block
    return None if first is None else first.recorded_allowed


class TestReportOrder:
    """Scenario: the output is deterministic, sorted by session id."""

    def test_sessions_are_sorted_by_id(self, project: Path) -> None:
        _session(project, "b", [50])
        _session(project, "a", [50])
        names = [s.session for s in replay_folder(*_cli_pair(project)).sessions]
        assert names == ["a", "b"]


class TestOutputLine:
    """Scenario: the blocked line shows the first blocked event and the reason."""

    def test_the_header_names_seq_and_tool(self, project: Path) -> None:
        _session(project, "s1", [150, 100])
        session = replay_folder(*_cli_pair(project)).blocked[0]
        assert format_blocked(session)[0].startswith("BLOCKED s1 seq=2 tool=refund ")

    def test_the_reason_line_carries_the_rule_text(self, project: Path) -> None:
        _session(project, "s1", [150, 100])
        session = replay_folder(*_cli_pair(project)).blocked[0]
        assert format_blocked(session)[1] == (
            "  reason: Denied by refund-session-cap: "
            "refund of 100 would take this session past its 200 limit."
        )

    def test_control_characters_from_a_trace_are_not_echoed(self, project: Path) -> None:
        hostile = Event(
            session="s1",
            seq=1,
            ts=TS,
            call=Call(tool="refund", args={"order": "10\x1b[31m42", "amount": 150}),
            result={"ok": True},
            verdict=ALLOWED,
        )
        write_events(
            project / "traces" / "s1.jsonl",
            [_terms("s1"), hostile, _refund("s1", 2, 100)],
        )
        session = replay_folder(*_cli_pair(project)).blocked[0]
        assert "\x1b" not in format_blocked(session)[0]


class TestCannotRun:
    """Scenario (sad path): the replay stops with exit 2 and never reports a clean session."""

    def test_a_corrupt_trace_line_exits_two(self, project: Path) -> None:
        _session(project, "a", [50])
        (project / "traces" / "b.jsonl").write_text("not json\n")
        assert run_replay(_cli_traces(project)) == ERROR_EXIT

    def test_a_corrupt_trace_line_is_named_by_file_and_line(
        self, project: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (project / "traces" / "b.jsonl").write_text("not json\n")
        run_replay(_cli_traces(project))
        assert "b.jsonl:1" in capsys.readouterr().err

    def test_a_corrupt_trace_prints_no_blocked_session(
        self, project: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _session(project, "a", [150, 100])
        (project / "traces" / "b.jsonl").write_text("not json\n")
        run_replay(_cli_traces(project))
        assert capsys.readouterr().out == ""

    def test_an_empty_traces_folder_exits_two(self, project: Path) -> None:
        (project / "empty").mkdir()
        assert run_replay([str(project / "empty"), "--rules", str(project / "rules")]) == (
            ERROR_EXIT
        )

    def test_a_missing_traces_folder_exits_two(self, project: Path) -> None:
        assert run_replay([str(project / "nope"), "--rules", str(project / "rules")]) == (
            ERROR_EXIT
        )

    def test_bad_rules_exit_two(self, project: Path) -> None:
        (project / "bad").mkdir()
        (project / "bad" / "broken.dw").write_text("this is not a rule\n")
        _session(project, "s1", [50])
        assert run_replay([str(project / "traces"), "--rules", str(project / "bad")]) == (
            ERROR_EXIT
        )

    def test_missing_rules_exit_two(self, project: Path) -> None:
        _session(project, "s1", [50])
        assert run_replay([str(project / "traces"), "--rules", str(project / "nope")]) == (
            ERROR_EXIT
        )

    def test_a_clean_run_exits_zero(self, project: Path) -> None:
        _session(project, "s1", [50])
        assert run_replay(_cli_traces(project)) == ALLOWED_EXIT

    def test_a_blocked_run_exits_one(self, project: Path) -> None:
        _session(project, "s1", [150, 100])
        assert run_replay(_cli_traces(project)) == BLOCKED_EXIT

    def test_traces_are_not_written(self, project: Path) -> None:
        _session(project, "s1", [150, 100])
        before = (project / "traces" / "s1.jsonl").read_bytes()
        run_replay(_cli_traces(project))
        assert (project / "traces" / "s1.jsonl").read_bytes() == before

    def test_a_symlinked_trace_exits_two(self, project: Path) -> None:
        _session(project, "real", [50])
        (project / "real").mkdir()
        (project / "real" / "ok.jsonl").write_bytes(
            (project / "traces" / "real.jsonl").read_bytes()
        )
        (project / "traces" / "real.jsonl").unlink()
        (project / "traces" / "link.jsonl").symlink_to("../real/ok.jsonl")
        assert run_replay(_cli_traces(project)) == ERROR_EXIT

    def test_a_symlinked_trace_is_named_as_refused(
        self, project: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (project / "traces" / "link.jsonl").symlink_to("../nowhere.jsonl")
        run_replay(_cli_traces(project))
        assert "refusing symlinked trace" in capsys.readouterr().err

    def test_a_dangling_symlink_exits_two(self, project: Path) -> None:
        (project / "traces" / "dangling.jsonl").symlink_to("../nowhere.jsonl")
        assert run_replay(_cli_traces(project)) == ERROR_EXIT

    def test_a_file_name_that_is_not_a_session_id_exits_two(self, project: Path) -> None:
        (project / "traces" / "bad name.jsonl").write_text("not json\n")
        assert run_replay(_cli_traces(project)) == ERROR_EXIT

    def test_a_file_name_that_is_not_a_session_id_is_named(
        self, project: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (project / "traces" / "bad name.jsonl").write_text("not json\n")
        run_replay(_cli_traces(project))
        assert "bad name.jsonl" in capsys.readouterr().err

    def test_a_deeply_nested_trace_exits_two(self, project: Path) -> None:
        (project / "traces" / "deep.jsonl").write_text("[" * 100000 + "\n")
        assert run_replay(_cli_traces(project)) == ERROR_EXIT

    def test_an_unexpected_error_exits_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def broken(*_args: object) -> object:
            raise RuntimeError("boom")

        monkeypatch.setattr(replay_module, "replay_folder", broken)
        assert run_replay(_cli_traces(project)) == ERROR_EXIT

    def test_an_unexpected_error_is_reported_on_stderr(
        self, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def broken(*_args: object) -> object:
            raise RuntimeError("boom")

        monkeypatch.setattr(replay_module, "replay_folder", broken)
        run_replay(_cli_traces(project))
        assert "unexpected error RuntimeError" in capsys.readouterr().err

    def test_the_traces_flag_is_an_alias_for_the_folder(self, project: Path) -> None:
        _session(project, "s1", [150, 100])
        argv = ["--traces", str(project / "traces"), "--rules", str(project / "rules")]
        assert run_replay(argv) == BLOCKED_EXIT

    def test_giving_the_folder_twice_exits_two(self, project: Path) -> None:
        _session(project, "s1", [50])
        folder = str(project / "traces")
        argv = [folder, "--traces", folder, "--rules", str(project / "rules")]
        assert run_replay(argv) == ERROR_EXIT


class TestRealProcess:
    """Scenario: the real `greenflag replay` entry point, run as a subprocess."""

    def test_the_process_exits_one_when_a_session_is_blocked(self, project: Path) -> None:
        _session(project, "s1", [150, 100])
        assert _subprocess_replay(project).returncode == BLOCKED_EXIT

    def test_the_process_exits_two_for_a_deeply_nested_trace(self, project: Path) -> None:
        (project / "traces" / "deep.jsonl").write_text("[" * 100000 + "\n")
        assert _subprocess_replay(project).returncode == ERROR_EXIT

    def test_the_process_prints_the_blocked_session(self, project: Path) -> None:
        _session(project, "s1", [150, 100])
        assert _subprocess_replay(project).stdout.startswith("BLOCKED s1 seq=2 tool=refund ")


def _subprocess_replay(project: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "agent_greenflag.cli", "replay", "traces", "--rules", "rules"],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
    )


def _summary(project: Path) -> str:
    return format_summary(replay_folder(*_cli_pair(project)))


class TestSummaryLine:
    """Scenario: the last line counts sessions, blocked sessions and clean sessions affected."""

    def test_one_session_is_singular(self, project: Path) -> None:
        _session(project, "s1", [50])
        assert _summary(project) == "1 session, 0 would be blocked, 0 clean sessions affected"

    def test_two_sessions_are_plural(self, project: Path) -> None:
        _session(project, "s1", [50])
        _session(project, "s2", [50])
        assert _summary(project) == "2 sessions, 0 would be blocked, 0 clean sessions affected"

    def test_one_blocked_clean_session_is_singular(self, project: Path) -> None:
        _session(project, "s1", [150, 100])
        assert _summary(project) == "1 session, 1 would be blocked, 1 clean session affected"

    def test_a_blocked_session_with_a_recorded_denial_is_not_clean_affected(
        self, project: Path
    ) -> None:
        _session(project, "s1", [150, 100], recorded=False)
        assert _summary(project) == "1 session, 1 would be blocked, 0 clean sessions affected"

    def test_blocked_counts_sessions_not_events(self, project: Path) -> None:
        _session(project, "s1", [150, 100, 100])
        assert _summary(project) == "1 session, 1 would be blocked, 1 clean session affected"

    def test_the_summary_names_no_session(self, project: Path) -> None:
        _session(project, "zeta", [150, 100])
        assert "zeta" not in _summary(project)

    def test_the_summary_holds_no_control_characters_from_a_trace(self, project: Path) -> None:
        hostile = Event(
            session="s1",
            seq=1,
            ts=TS,
            call=Call(tool="refund", args={"order": "10\x1b[31m42", "amount": 150}),
            result={"ok": True},
            verdict=ALLOWED,
        )
        write_events(project / "traces" / "s1.jsonl", [_terms("s1"), hostile])
        assert _summary(project).isprintable()

    def test_the_summary_is_the_last_line_of_a_blocked_run(
        self, project: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _session(project, "s1", [150, 100])
        run_replay(_cli_traces(project))
        last = capsys.readouterr().out.splitlines()[-1]
        assert last == "1 session, 1 would be blocked, 1 clean session affected"

    def test_a_clean_run_prints_the_summary(
        self, project: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _session(project, "s1", [50])
        run_replay(_cli_traces(project))
        last = capsys.readouterr().out.splitlines()[-1]
        assert last == "1 session, 0 would be blocked, 0 clean sessions affected"

    def test_an_error_prints_no_summary(
        self, project: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        run_replay([str(project / "nope"), "--rules", str(project / "rules")])
        assert capsys.readouterr().out == ""

    def test_a_clean_session_denied_by_a_new_rule_exits_one(self, project: Path) -> None:
        _session(project, "s1", [50])
        rules = project / "rules" / "refunds.dw"
        rules.write_text(rules.read_text() + TOO_STRICT_RULE)
        assert run_replay(_cli_traces(project)) == BLOCKED_EXIT


IMPORTED = Verdict(allowed=True, rule_ids=(), reason=IMPORTED_REASON)


def _imported_session(
    project: Path,
    session: str,
    amounts: list[int],
    *,
    terms: Verdict = IMPORTED,
    refunds: Verdict = IMPORTED,
) -> None:
    """A session like _session, with every event carrying the given recorded verdicts."""
    events = [dataclasses.replace(_terms(session), verdict=terms)]
    events += [
        dataclasses.replace(_refund(session, seq, amount), verdict=refunds)
        for seq, amount in enumerate(amounts, 1)
    ]
    write_events(project / "traces" / f"{session}.jsonl", events)


class TestImportedSessionsInSummary:
    """Scenario: imported sessions are counted apart, and only when there are some."""

    def test_one_imported_clean_session_is_counted(self, project: Path) -> None:
        _imported_session(project, "s1", [50])
        assert _summary(project) == (
            "1 session, 0 would be blocked, 0 clean sessions affected, 1 imported"
        )

    def test_two_imported_sessions_are_counted(self, project: Path) -> None:
        _imported_session(project, "s1", [50])
        _imported_session(project, "s2", [50])
        assert _summary(project) == (
            "2 sessions, 0 would be blocked, 0 clean sessions affected, 2 imported"
        )

    def test_an_imported_blocked_session_is_not_clean_affected(self, project: Path) -> None:
        _imported_session(project, "s1", [150, 100])
        assert _summary(project) == (
            "1 session, 1 would be blocked, 0 clean sessions affected, 1 imported"
        )

    def test_an_imported_blocked_session_is_still_blocked(self, project: Path) -> None:
        _imported_session(project, "s1", [150, 100])
        assert len(replay_folder(*_cli_pair(project)).blocked) == 1

    def test_an_imported_session_is_counted_when_blocked_or_not(self, project: Path) -> None:
        _imported_session(project, "s1", [150, 100])
        _imported_session(project, "s2", [50])
        assert replay_folder(*_cli_pair(project)).imported_count == 2

    def test_a_mixed_session_is_not_imported(self, project: Path) -> None:
        _imported_session(project, "s1", [150, 100], refunds=ALLOWED)
        assert _summary(project) == "1 session, 1 would be blocked, 1 clean session affected"

    def test_a_session_with_one_other_reason_is_not_imported(self, project: Path) -> None:
        _imported_session(project, "s1", [150, 100], terms=ALLOWED)
        assert _summary(project) == "1 session, 1 would be blocked, 1 clean session affected"

    def test_a_reason_that_only_starts_with_the_import_text_is_not_imported(
        self, project: Path
    ) -> None:
        longer = Verdict(allowed=True, rule_ids=(), reason=IMPORTED_REASON + " and more")
        _imported_session(project, "s1", [150, 100], terms=longer, refunds=longer)
        assert _summary(project) == "1 session, 1 would be blocked, 1 clean session affected"

    def test_an_empty_session_is_not_imported(self, project: Path) -> None:
        write_events(project / "traces" / "s1.jsonl", [])
        assert _summary(project) == "1 session, 0 would be blocked, 0 clean sessions affected"

    def test_the_imported_count_is_on_the_last_line_of_a_run(
        self, project: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _imported_session(project, "s1", [50])
        run_replay(_cli_traces(project))
        last = capsys.readouterr().out.splitlines()[-1]
        assert last == "1 session, 0 would be blocked, 0 clean sessions affected, 1 imported"
