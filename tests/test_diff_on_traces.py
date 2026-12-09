"""STORY-026 to STORY-028: `greenflag diff OLD NEW --traces DIR` over recorded sessions.

Entry point: the installed `greenflag` console script.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest

from agent_greenflag.console_script import CONSOLE_SCRIPT
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.traces import write_events

SUBPROCESS_TIMEOUT_SECONDS = 60
OLD_RULE = 'forbid refund-limit on refund when call.amount > 100 say "over the limit"\n'
LOOSER_RULE = 'forbid refund-limit on refund when call.amount > 200 say "over the limit"\n'
STRICTER_RULE = 'forbid refund-limit on refund when call.amount > 50 say "over the limit"\n'
TRACE_MARKER = "TRACE-TEXT-MARKER"


class Run(NamedTuple):
    code: int
    out: str
    err: str


def _run(root: Path, *args: str) -> Run:
    done = subprocess.run(
        [str(CONSOLE_SCRIPT), *args],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )
    return Run(done.returncode, done.stdout, done.stderr)


def _event(session: str, seq: int, amount: int, allowed: bool = True) -> Event:
    return Event(
        session=session,
        seq=seq,
        ts=f"2026-12-04T09:0{seq}:00Z",
        call=Call(tool="refund", args={"amount": amount}),
        result={"ok": True},
        verdict=Verdict(allowed=allowed, rule_ids=(), reason=""),
    )


def _workspace(root: Path, old: str, new: str, sessions: dict[str, list[int]]) -> Path:
    """Folders old/ and new/ with one rule file each, and traces/ with one file per session."""
    for name, text in (("old", old), ("new", new)):
        (root / name).mkdir()
        (root / name / "refunds.dw").write_text(text)
    (root / "traces").mkdir()
    for session, amounts in sessions.items():
        events = [_event(session, i, amount) for i, amount in enumerate(amounts)]
        write_events(root / "traces" / f"{session}.jsonl", events)
    return root


@pytest.fixture
def loosened(tmp_path: Path) -> Path:
    return _workspace(tmp_path, OLD_RULE, LOOSER_RULE, {"s1": [10, 20, 150]})


class TestALoosenedRule:
    """Scenario: the refund limit goes from 100 to 200 and s1 refunds 150 on its third call."""

    def test_it_reads_as_more_permissive(self, loosened: Path) -> None:
        assert (
            "MORE PERMISSIVE" in _run(loosened, "diff", "old/", "new/", "--traces", "traces/").out
        )

    def test_it_exits_one(self, loosened: Path) -> None:
        assert _run(loosened, "diff", "old/", "new/", "--traces", "traces/").code == 1

    def test_the_summary_counts_sessions_calls_and_rules(self, loosened: Path) -> None:
        last = _run(loosened, "diff", "old/", "new/", "--traces", "traces/").out.splitlines()[-1]
        assert last == (
            "MORE PERMISSIVE over 1 session, 3 calls: 1 session(s) differ, 1 rule(s) changed"
        )

    def test_it_names_the_changed_rule(self, loosened: Path) -> None:
        assert "refund-limit" in _run(loosened, "diff", "old/", "new/", "--traces", "traces/").out

    def test_it_names_the_first_changed_call_of_the_session(self, loosened: Path) -> None:
        lines = _run(loosened, "diff", "old/", "new/", "--traces", "traces/").out.splitlines()
        assert [ln for ln in lines if "s1" in ln and "call 3" in ln]


class TestATightenedRule:
    """Scenario: the same folders swapped, so the new rules deny more."""

    def test_it_reads_as_less_permissive(self, loosened: Path) -> None:
        out = _run(loosened, "diff", "new/", "old/", "--traces", "traces/").out
        assert "LESS PERMISSIVE" in out


class TestAChangeInBothDirections:
    """Scenario: the new rules allow s1's 110 and deny s2's 90."""

    def test_it_reads_as_mixed(self, tmp_path: Path) -> None:
        new = (
            'forbid refund-limit on refund when call.amount > 120 say "x"\n'
            'forbid refund-floor on refund when call.amount < 100 say "y"\n'
        )
        root = _workspace(tmp_path, OLD_RULE, new, {"s1": [110], "s2": [90]})
        assert "MIXED" in _run(root, "diff", "old/", "new/", "--traces", "traces/").out


class TestIdenticalRules:
    """Scenario: two folders with the same rules."""

    @pytest.fixture
    def run(self, tmp_path: Path) -> Run:
        root = _workspace(tmp_path, OLD_RULE, OLD_RULE, {"s1": [10, 150]})
        return _run(root, "diff", "old/", "new/", "--traces", "traces/")

    def test_the_exit_code_is_zero(self, run: Run) -> None:
        assert run.code == 0

    def test_the_output_says_there_is_no_change(self, run: Run) -> None:
        assert "no change" in run.out.lower()

    def test_an_unaffected_session_is_not_listed(self, run: Run) -> None:
        assert "s1" not in run.out

    def test_the_summary_counts_the_replayed_sessions_and_calls(self, run: Run) -> None:
        assert run.out.splitlines()[-1] == "no change over 1 session, 2 calls"


class TestEitherSideMayBeOneFile:
    """Scenario: OLD is a folder and NEW is one .dw file."""

    def test_the_exit_code_is_not_an_error(self, loosened: Path) -> None:
        (loosened / "draft.dw").write_text(LOOSER_RULE)
        code = _run(loosened, "diff", "old/", "draft.dw", "--traces", "traces/").code
        assert code in (0, 1)


class TestBadInput:
    """Scenario (sad path): a missing side, a missing traces folder."""

    def test_a_missing_side_exits_two(self, loosened: Path) -> None:
        assert _run(loosened, "diff", "nowhere/", "new/", "--traces", "traces/").code == 2

    def test_a_missing_side_is_named(self, loosened: Path) -> None:
        assert "nowhere" in _run(loosened, "diff", "nowhere/", "new/", "--traces", "traces/").err

    def test_a_missing_side_is_one_line(self, loosened: Path) -> None:
        err = _run(loosened, "diff", "nowhere/", "new/", "--traces", "traces/").err
        assert len(err.splitlines()) == 1

    def test_a_missing_traces_folder_exits_two(self, tmp_path: Path) -> None:
        root = _workspace(tmp_path, OLD_RULE, LOOSER_RULE, {})
        (root / "traces").rmdir()
        assert _run(root, "diff", "old/", "new/").code == 2

    def test_the_help_has_no_stale_sprint_text(self, tmp_path: Path) -> None:
        assert "planned for sprint 2" not in _run(tmp_path, "diff", "--help").out


class TestRuleIdsMatchIgnoringCase:
    """Scenario: the same rule body under ids that differ only in case."""

    @pytest.fixture
    def run(self, tmp_path: Path) -> Run:
        old = OLD_RULE.replace("refund-limit", "Refund-Limit")
        root = _workspace(tmp_path, old, OLD_RULE, {"s1": [10]})
        return _run(root, "diff", "old/", "new/", "--traces", "traces/")

    def test_the_exit_code_is_one(self, run: Run) -> None:
        assert run.code == 1

    def test_the_rule_is_reported_as_changed_under_its_new_id(self, run: Run) -> None:
        assert "rule changed: refund-limit" in run.out.splitlines()


class TestRecordedVerdictIsIgnored:
    """Scenario: s1 recorded a denial for 150, but both rule sets allow 150."""

    @pytest.fixture
    def run(self, tmp_path: Path) -> Run:
        root = _workspace(tmp_path, LOOSER_RULE, LOOSER_RULE, {})
        write_events(root / "traces" / "s1.jsonl", [_event("s1", 0, 150, allowed=False)])
        return _run(root, "diff", "old/", "new/", "--traces", "traces/")

    def test_the_exit_code_is_zero(self, run: Run) -> None:
        assert run.code == 0

    def test_the_output_says_there_is_no_change(self, run: Run) -> None:
        assert "no change" in run.out.lower()


class TestDuplicateRuleIdExitsTwo:
    """Scenario: one rule set defines refund-limit in two files."""

    @pytest.fixture
    def run(self, tmp_path: Path) -> Run:
        root = _workspace(tmp_path, OLD_RULE, OLD_RULE, {"s1": [10]})
        (root / "old" / "more.dw").write_text(OLD_RULE)
        return _run(root, "diff", "old/", "new/", "--traces", "traces/")

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_the_error_names_the_problem_on_one_line(self, run: Run) -> None:
        assert len(run.err.splitlines()) == 1


class TestCorruptTraceExitsTwo:
    """Scenario: the second line of s1's trace is not JSON."""

    @pytest.fixture
    def run(self, tmp_path: Path) -> Run:
        root = _workspace(tmp_path, OLD_RULE, LOOSER_RULE, {"s1": [10]})
        with (root / "traces" / "s1.jsonl").open("a", encoding="utf-8") as handle:
            handle.write("not json\n")
        return _run(root, "diff", "old/", "new/", "--traces", "traces/")

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_the_error_names_the_file_and_line(self, run: Run) -> None:
        assert "s1.jsonl:2" in run.err


class TestSummaryNeverEchoesTraceText:
    """Scenario: a call whose args carry text from the trace."""

    @pytest.fixture
    def run(self, tmp_path: Path) -> Run:
        root = _workspace(tmp_path, OLD_RULE, LOOSER_RULE, {})
        marked = Event(
            session="s1",
            seq=0,
            ts="2026-12-04T09:00:00Z",
            call=Call(tool="refund", args={"amount": 150, "note": TRACE_MARKER}),
            result={"ok": True},
            verdict=Verdict(allowed=True, rule_ids=(), reason=""),
        )
        write_events(root / "traces" / "s1.jsonl", [marked])
        return _run(root, "diff", "old/", "new/", "--traces", "traces/")

    def test_the_summary_line_has_no_trace_text(self, run: Run) -> None:
        assert TRACE_MARKER not in run.out.splitlines()[-1]


class TestARuleChangeWithNoCallChange:
    """Scenario: the limit moves from 100 to 200 but no session refunds between them."""

    @pytest.fixture
    def run(self, tmp_path: Path) -> Run:
        root = _workspace(tmp_path, OLD_RULE, LOOSER_RULE, {"s1": [10, 20]})
        return _run(root, "diff", "old/", "new/", "--traces", "traces/")

    def test_the_exit_code_is_one(self, run: Run) -> None:
        assert run.code == 1

    def test_the_summary_says_same_outcomes(self, run: Run) -> None:
        assert run.out.splitlines()[-1].startswith("SAME OUTCOMES")

    def test_the_summary_counts_the_replayed_calls(self, run: Run) -> None:
        assert run.out.splitlines()[-1] == (
            "SAME OUTCOMES over 1 session, 2 calls (no recorded call differs): 1 rule(s) changed"
        )

    def test_no_session_is_listed(self, run: Run) -> None:
        assert "s1" not in run.out


class TestAControlCharacterInArguments:
    """Scenario: a bad option carrying an escape and a newline."""

    @pytest.fixture
    def run(self, loosened: Path) -> Run:
        return _run(loosened, "diff", "old/", "new/", "--bogus\x1b[31m\nfoo")

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_stderr_has_no_escape_character(self, run: Run) -> None:
        assert "\x1b" not in run.err

    def test_stderr_is_one_line(self, run: Run) -> None:
        assert len(run.err.splitlines()) == 1
