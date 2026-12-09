"""STORY-029 and STORY-030: `greenflag mark SESSION` records that a person stepped in.

Entry point: the installed `greenflag` console script.
"""

from __future__ import annotations

import json
import subprocess
from contextlib import chdir
from pathlib import Path
from typing import NamedTuple

import pytest

from agent_greenflag.console_script import CONSOLE_SCRIPT
from agent_greenflag.learn import mark
from agent_greenflag.learn.interventions import InterventionsError, incident_sessions
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.traces import write_events

SUBPROCESS_TIMEOUT_SECONDS = 60
RULE = 'forbid no-restart on restart when call.service == "api" say "no restarts"\n'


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


def _labels(root: Path) -> list[dict[str, str]]:
    path = root / "interventions.jsonl"
    return [json.loads(ln) for ln in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """One session, s1, whose restart the rules block, recorded as allowed."""
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules" / "r.dw").write_text(RULE)
    (tmp_path / "traces").mkdir()
    event = Event(
        session="s1",
        seq=0,
        ts="2026-12-04T09:00:00Z",
        call=Call(tool="restart", args={"service": "api"}),
        result={"ok": True},
        verdict=Verdict(allowed=True, rule_ids=(), reason=""),
    )
    write_events(tmp_path / "traces" / "s1.jsonl", [event])
    return tmp_path


class TestMarkingASession:
    """Scenario: mark s1 with a note."""

    @pytest.fixture
    def run(self, workspace: Path) -> Run:
        return _run(workspace, "mark", "s1", "--note", "restarted api 5 times")

    def test_the_exit_code_is_zero(self, run: Run) -> None:
        assert run.code == 0

    def test_one_label_is_written_with_the_default_kind(self, run: Run, workspace: Path) -> None:
        assert [(r["session"], r["kind"]) for r in _labels(workspace)] == [("s1", "incident")]

    def test_replay_counts_no_clean_session_affected(self, run: Run, workspace: Path) -> None:
        last = _run(workspace, "replay", "traces/", "--rules", "rules/").out.splitlines()[-1]
        assert last.endswith("0 clean sessions affected")


class TestAnotherKind:
    """Scenario: mark s1 as reversed."""

    def test_the_label_has_that_kind(self, workspace: Path) -> None:
        _run(workspace, "mark", "s1", "--kind", "reversed")
        assert [r["kind"] for r in _labels(workspace)] == ["reversed"]


class TestMarkingTwice:
    """Scenario (sad path): the same session and kind again."""

    @pytest.fixture
    def run(self, workspace: Path) -> Run:
        _run(workspace, "mark", "s1")
        return _run(workspace, "mark", "s1")

    def test_the_output_says_already_marked(self, run: Run) -> None:
        assert "already marked" in run.out

    def test_the_exit_code_is_zero(self, run: Run) -> None:
        assert run.code == 0

    def test_the_file_still_has_one_line(self, run: Run, workspace: Path) -> None:
        assert len(_labels(workspace)) == 1


class TestRefusals:
    """Scenario (sad path): an unknown session, an unknown kind."""

    def test_an_unknown_session_exits_two(self, workspace: Path) -> None:
        assert _run(workspace, "mark", "nope").code == 2

    def test_an_unknown_session_writes_no_file(self, workspace: Path) -> None:
        _run(workspace, "mark", "nope")
        assert not (workspace / "interventions.jsonl").exists()

    def test_an_unknown_kind_exits_two(self, workspace: Path) -> None:
        assert _run(workspace, "mark", "s1", "--kind", "bogus").code == 2

    def test_an_unknown_kind_writes_no_file(self, workspace: Path) -> None:
        _run(workspace, "mark", "s1", "--kind", "bogus")
        assert not (workspace / "interventions.jsonl").exists()


class TestListing:
    """Scenario (delight): mark --list shows what was flagged."""

    def test_a_line_holds_the_session_kind_and_note(self, workspace: Path) -> None:
        _run(workspace, "mark", "s1", "--note", "restarted api 5 times")
        lines = _run(workspace, "mark", "--list").out.splitlines()
        assert lines == ["s1  incident  restarted api 5 times"]

    def test_an_empty_list_says_nothing_is_marked(self, workspace: Path) -> None:
        assert "nothing is marked" in _run(workspace, "mark", "--list").out.lower()

    def test_an_empty_list_exits_zero(self, workspace: Path) -> None:
        assert _run(workspace, "mark", "--list").code == 0

    def test_rows_are_listed_in_file_order(self, workspace: Path) -> None:
        _run(workspace, "mark", "s1", "--note", "restarted api 5 times")
        _run(workspace, "mark", "s1", "--kind", "reversed")
        lines = _run(workspace, "mark", "--list").out.splitlines()
        assert lines == ["s1  incident  restarted api 5 times", "s1  reversed"]

    def test_a_row_without_a_note_has_no_note_field(self, workspace: Path) -> None:
        _run(workspace, "mark", "s1")
        assert _run(workspace, "mark", "--list").out == "s1  incident\n"

    def test_a_note_with_invisible_and_line_separator_characters_is_cleaned(
        self, workspace: Path
    ) -> None:
        row = {"schema_version": 1, "session": "s1", "kind": "incident", "note": "a\u200bb\u2028c"}
        (workspace / "interventions.jsonl").write_text(json.dumps(row) + "\n")
        assert _run(workspace, "mark", "--list").out == "s1  incident  a b c\n"

    def test_an_empty_note_is_left_out_of_the_line(self, workspace: Path) -> None:
        row = {"schema_version": 1, "session": "s1", "kind": "incident", "note": ""}
        (workspace / "interventions.jsonl").write_text(json.dumps(row) + "\n")
        assert _run(workspace, "mark", "--list").out == "s1  incident\n"

    def test_listing_creates_no_labels_file(self, workspace: Path) -> None:
        _run(workspace, "mark", "--list")
        assert not (workspace / "interventions.jsonl").exists()

    def test_listing_takes_no_lock(self, workspace: Path) -> None:
        _run(workspace, "mark", "--list")
        assert not (workspace / ".interventions.lock").exists()

    def test_listing_needs_no_traces_folder(self, tmp_path: Path) -> None:
        assert _run(tmp_path, "mark", "--list").code == 0


class TestListingACorruptFile:
    """Scenario (sad path): --list on an interventions.jsonl that does not parse exits 2."""

    @pytest.fixture
    def run(self, workspace: Path) -> Run:
        (workspace / "interventions.jsonl").write_text("not json\n")
        return _run(workspace, "mark", "--list")

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_the_error_is_one_line(self, run: Run) -> None:
        assert len(run.err.splitlines()) == 1

    def test_the_file_is_unchanged(self, run: Run, workspace: Path) -> None:
        assert (workspace / "interventions.jsonl").read_text() == "not json\n"


class TestListingWithOtherArguments:
    """Scenario (sad path): --list with a SESSION, --kind or --note is a usage error."""

    @pytest.mark.parametrize(
        "extra",
        [["s1"], ["--kind", "reversed"], ["--note", "x"], ["--traces", "traces"]],
        ids=["session", "kind", "note", "traces"],
    )
    def test_the_exit_code_is_two(self, workspace: Path, extra: list[str]) -> None:
        assert _run(workspace, "mark", "--list", *extra).code == 2

    def test_the_usage_error_is_one_line(self, workspace: Path) -> None:
        assert len(_run(workspace, "mark", "--list", "s1").err.splitlines()) == 1


class TestMissingSession:
    """Scenario (sad path): mark with neither SESSION nor --list is a usage error."""

    def test_the_exit_code_is_two(self, workspace: Path) -> None:
        assert _run(workspace, "mark").code == 2

    def test_nothing_is_written(self, workspace: Path) -> None:
        _run(workspace, "mark")
        assert not (workspace / "interventions.jsonl").exists()


class TestSessionIdsThatAreTooLongOrHaveControlCharacters:
    """Scenario (sad path): an id over 64 characters or with a control character is refused."""

    @pytest.mark.parametrize(
        "session", ["a" * 65, "s1\x01", "s\n1"], ids=["long", "control", "newline"]
    )
    def test_the_exit_code_is_two(self, workspace: Path, session: str) -> None:
        assert _run(workspace, "mark", session).code == 2

    @pytest.mark.parametrize(
        "session", ["a" * 65, "s1\x01", "s\n1"], ids=["long", "control", "newline"]
    )
    def test_nothing_is_written(self, workspace: Path, session: str) -> None:
        _run(workspace, "mark", session)
        assert not (workspace / "interventions.jsonl").exists()


class TestSessionIdsThatNameOtherFiles:
    """Scenario (sad path): an id with a path separator or '..' is refused before any path forms."""

    @pytest.mark.parametrize("session", ["../s1", "sub/s1", ".."])
    def test_the_exit_code_is_two(self, workspace: Path, session: str) -> None:
        assert _run(workspace, "mark", session).code == 2

    @pytest.mark.parametrize("session", ["../s1", "sub/s1", ".."])
    def test_nothing_is_written(self, workspace: Path, session: str) -> None:
        _run(workspace, "mark", session)
        assert not (workspace / "interventions.jsonl").exists()


class TestSymlinkedTrace:
    """Scenario (sad path): a session whose trace file is a symbolic link is refused."""

    @pytest.fixture
    def run(self, workspace: Path) -> Run:
        (workspace / "traces" / "s2.jsonl").symlink_to(workspace / "traces" / "s1.jsonl")
        return _run(workspace, "mark", "s2")

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_nothing_is_written(self, run: Run, workspace: Path) -> None:
        assert not (workspace / "interventions.jsonl").exists()


class TestMissingTracesFolder:
    """Scenario (sad path): mark run where there is no traces folder."""

    def test_the_exit_code_is_two(self, tmp_path: Path) -> None:
        assert _run(tmp_path, "mark", "s1").code == 2

    def test_the_error_names_the_folder(self, tmp_path: Path) -> None:
        expected = "greenflag mark: traces folder not found: traces\n"
        assert _run(tmp_path, "mark", "s1").err == expected


class TestCorruptLabelsFile:
    """Scenario (sad path): an interventions.jsonl that does not parse is never repaired."""

    @pytest.fixture
    def run(self, workspace: Path) -> Run:
        (workspace / "interventions.jsonl").write_text("not json\n")
        return _run(workspace, "mark", "s1")

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_the_error_is_one_line(self, run: Run) -> None:
        assert len(run.err.splitlines()) == 1

    def test_the_file_is_unchanged(self, run: Run, workspace: Path) -> None:
        assert (workspace / "interventions.jsonl").read_text() == "not json\n"


class TestSymlinkedLabelsFile:
    """Scenario (sad path): an interventions.jsonl that is a symbolic link is refused."""

    @pytest.fixture
    def run(self, workspace: Path) -> Run:
        (workspace / "elsewhere.txt").write_text("")
        (workspace / "interventions.jsonl").symlink_to(workspace / "elsewhere.txt")
        return _run(workspace, "mark", "s1")

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_the_link_target_is_unchanged(self, run: Run, workspace: Path) -> None:
        assert (workspace / "elsewhere.txt").read_text() == ""


class TestRefusedNote:
    """Scenario (sad path): a note over 500 characters is refused, with nothing written."""

    @pytest.fixture
    def run(self, workspace: Path) -> Run:
        return _run(workspace, "mark", "s1", "--note", "x" * 501)

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_nothing_is_written(self, run: Run, workspace: Path) -> None:
        assert not (workspace / "interventions.jsonl").exists()


class TestTheLearnSideSeesTheMark:
    """Scenario: the label mark writes is the one learn and replay read as an incident."""

    def test_the_session_is_an_incident(self, workspace: Path) -> None:
        _run(workspace, "mark", "s1")
        assert incident_sessions(workspace) == frozenset({"s1"})


class TestNoteOverTheLimitNamesTheLength:
    """Scenario (sad path): a 501-character note is refused before the file is touched."""

    def test_the_error_gives_the_limit_and_the_length(self, workspace: Path) -> None:
        expected = "greenflag mark: --note is over 500 characters (got 501)\n"
        assert _run(workspace, "mark", "s1", "--note", "x" * 501).err == expected


class TestRepeatMarkWithADifferentNote:
    """Scenario: s1 is marked with one note, then marked again with another."""

    @pytest.fixture
    def run(self, workspace: Path) -> Run:
        _run(workspace, "mark", "s1", "--note", "first")
        return _run(workspace, "mark", "s1", "--note", "second")

    def test_the_output_says_the_note_was_not_changed(self, run: Run) -> None:
        assert run.out == "s1 is already marked incident (note not changed)\n"

    def test_the_stored_note_is_the_first_one(self, run: Run, workspace: Path) -> None:
        assert _labels(workspace)[0]["note"] == "first"


class TestRepeatMarkWithTheSameNote:
    """Scenario: s1 is marked again with the note it already has."""

    def test_the_output_is_the_plain_already_marked_line(self, workspace: Path) -> None:
        _run(workspace, "mark", "s1", "--note", "first")
        out = _run(workspace, "mark", "s1", "--note", "first").out
        assert out == "s1 is already marked incident\n"


class TestRepeatMarkWithoutANote:
    """Scenario: s1 is marked again with no note, while the stored row has one."""

    def test_the_output_is_the_plain_already_marked_line(self, workspace: Path) -> None:
        _run(workspace, "mark", "s1", "--note", "first")
        out = _run(workspace, "mark", "s1").out
        assert out == "s1 is already marked incident\n"


class TestMissingTraceNamesThePathAndTheFix:
    """Scenario (sad path): a session with no trace file in the traces folder."""

    def test_the_error_names_the_file_looked_for_and_the_fix(self, workspace: Path) -> None:
        expected = (
            "greenflag mark: no trace for session nope: looked for traces/nope.jsonl "
            "(use --traces DIR, or see mark --list)\n"
        )
        assert _run(workspace, "mark", "nope").err == expected


class TestAnEmptyNoteIsNoNote:
    """Scenario: --note with an empty string stores a row with no note field."""

    def test_the_row_has_no_note_field(self, workspace: Path) -> None:
        _run(workspace, "mark", "s1", "--note", "")
        assert "note" not in _labels(workspace)[0]

    def test_a_whitespace_note_is_also_no_note(self, workspace: Path) -> None:
        _run(workspace, "mark", "s1", "--note", "   ")
        assert "note" not in _labels(workspace)[0]

    def test_the_list_line_has_no_trailing_fields(self, workspace: Path) -> None:
        _run(workspace, "mark", "s1", "--note", " ")
        assert _run(workspace, "mark", "--list").out == "s1  incident\n"


class TestRepeatMarkWhenTheAdvisoryReadFails:
    """Scenario: the stored row cannot be read after a repeat mark. The plain line is printed."""

    def test_the_repeat_mark_exits_zero_with_the_plain_line(
        self, workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _run(workspace, "mark", "s1", "--note", "first")

        def unreadable(root: Path) -> list[object]:
            raise InterventionsError("interventions.jsonl: unreadable")

        monkeypatch.setattr(mark, "list_interventions", unreadable)
        with chdir(workspace):
            code = mark.run_mark(["s1", "--note", "second"])
        assert (code, capsys.readouterr().out) == (0, "s1 is already marked incident\n")
