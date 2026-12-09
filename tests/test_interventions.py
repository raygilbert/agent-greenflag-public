"""STORY-019: interventions.jsonl reads as typed rows, fails closed with file:line."""

from __future__ import annotations

import json
import multiprocessing
import os
import re
import stat
from pathlib import Path
from typing import cast

import pytest

from agent_greenflag.learn import interventions
from agent_greenflag.learn.interventions import (
    Intervention,
    InterventionKind,
    InterventionsError,
    append_intervention,
    incident_sessions,
    read_interventions,
)


def _row(**changes: object) -> str:
    row: dict[str, object] = {"schema_version": 1, "session": "s1", "kind": "incident"}
    row.update(changes)
    return json.dumps(row)


def _write(root: Path, *lines: str) -> None:
    (root / "interventions.jsonl").write_text("\n".join(lines) + "\n")


def test_a_missing_file_reads_as_empty(tmp_path: Path) -> None:
    assert read_interventions(tmp_path) == []


def test_a_row_reads_as_an_intervention(tmp_path: Path) -> None:
    _write(tmp_path, _row(note="paged at 3am"))
    assert read_interventions(tmp_path) == [Intervention("s1", "incident", "paged at 3am")]


def test_the_note_is_optional(tmp_path: Path) -> None:
    _write(tmp_path, _row(kind="reversed"))
    assert read_interventions(tmp_path) == [Intervention("s1", "reversed", None)]


def test_blank_lines_are_skipped(tmp_path: Path) -> None:
    _write(tmp_path, _row(), "", _row(session="s2", kind="overridden"))
    assert [i.session for i in read_interventions(tmp_path)] == ["s1", "s2"]


def test_a_bad_line_names_file_and_line(tmp_path: Path) -> None:
    _write(tmp_path, _row(), "{not json")
    with pytest.raises(InterventionsError) as raised:
        read_interventions(tmp_path)
    assert str(raised.value) == f"{tmp_path / 'interventions.jsonl'}:2: invalid JSON"


def test_a_wrong_schema_version_names_file_and_line(tmp_path: Path) -> None:
    _write(tmp_path, _row(schema_version=2))
    with pytest.raises(
        InterventionsError, match=r"interventions\.jsonl:1: schema_version must be 1"
    ):
        read_interventions(tmp_path)


def test_a_missing_schema_version_is_refused(tmp_path: Path) -> None:
    _write(tmp_path, json.dumps({"session": "s1", "kind": "incident"}))
    with pytest.raises(InterventionsError, match=r":1: schema_version must be 1"):
        read_interventions(tmp_path)


def test_an_unknown_kind_is_refused(tmp_path: Path) -> None:
    _write(tmp_path, _row(kind="oops"))
    with pytest.raises(InterventionsError, match=r":1: field 'kind' must be one of"):
        read_interventions(tmp_path)


def test_a_non_object_line_is_refused(tmp_path: Path) -> None:
    _write(tmp_path, "[1]")
    with pytest.raises(InterventionsError, match=r":1: expected a JSON object"):
        read_interventions(tmp_path)


def test_a_bad_session_id_is_refused(tmp_path: Path) -> None:
    _write(tmp_path, _row(session="../etc"))
    with pytest.raises(InterventionsError, match=r":1: field 'session' is not a valid session id"):
        read_interventions(tmp_path)


def test_a_non_string_note_is_refused(tmp_path: Path) -> None:
    _write(tmp_path, _row(note=5))
    with pytest.raises(InterventionsError, match=r":1: field 'note' must be str"):
        read_interventions(tmp_path)


def test_an_overlong_note_is_refused(tmp_path: Path) -> None:
    _write(tmp_path, _row(note="x" * (interventions.MAX_NOTE_CHARS + 1)))
    with pytest.raises(InterventionsError, match=r":1: field 'note' is over"):
        read_interventions(tmp_path)


def test_invalid_utf8_is_refused(tmp_path: Path) -> None:
    (tmp_path / "interventions.jsonl").write_bytes(b"\xff\xfe\n")
    with pytest.raises(InterventionsError, match=r":1: invalid UTF-8"):
        read_interventions(tmp_path)


def test_an_oversized_file_is_refused(tmp_path: Path) -> None:
    (tmp_path / "interventions.jsonl").write_bytes(b"x" * (interventions.MAX_FILE_BYTES + 1))
    with pytest.raises(InterventionsError, match=r"file is over"):
        read_interventions(tmp_path)


def test_a_symlink_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real.jsonl"
    real.write_text(_row() + "\n")
    (tmp_path / "interventions.jsonl").symlink_to(real)
    with pytest.raises(InterventionsError, match=r"symlink"):
        read_interventions(tmp_path)


def test_a_dangling_symlink_is_refused(tmp_path: Path) -> None:
    (tmp_path / "interventions.jsonl").symlink_to(tmp_path / "nowhere")
    with pytest.raises(InterventionsError, match=r"symlink"):
        read_interventions(tmp_path)


def test_a_directory_in_its_place_is_refused(tmp_path: Path) -> None:
    (tmp_path / "interventions.jsonl").mkdir()
    with pytest.raises(InterventionsError, match=r"not a regular file"):
        read_interventions(tmp_path)


def test_a_fifo_in_its_place_is_refused(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "interventions.jsonl")
    with pytest.raises(InterventionsError, match=r"not a regular file"):
        read_interventions(tmp_path)


def test_deep_nesting_is_refused_with_file_and_line(tmp_path: Path) -> None:
    _write(tmp_path, "[" * 100_000)
    with pytest.raises(InterventionsError, match=r"interventions\.jsonl:1: nested too deeply"):
        read_interventions(tmp_path)


def test_a_huge_integer_version_is_refused_with_file_and_line(tmp_path: Path) -> None:
    _write(tmp_path, '{"schema_version": ' + "9" * 5000 + ', "session": "s1", "kind": "incident"}')
    with pytest.raises(InterventionsError, match=r"interventions\.jsonl:1: invalid JSON"):
        read_interventions(tmp_path)


def test_a_huge_integer_note_is_refused_with_file_and_line(tmp_path: Path) -> None:
    _write(
        tmp_path,
        '{"schema_version": 1, "session": "s1", "kind": "incident", "note": ' + "9" * 5000 + "}",
    )
    with pytest.raises(InterventionsError, match=r"interventions\.jsonl:1: invalid JSON"):
        read_interventions(tmp_path)


def test_a_true_version_is_refused(tmp_path: Path) -> None:
    _write(tmp_path, _row(schema_version=True))
    with pytest.raises(InterventionsError, match=r":1: schema_version must be 1"):
        read_interventions(tmp_path)


def test_a_float_version_is_refused(tmp_path: Path) -> None:
    _write(tmp_path, _row(schema_version=1.0))
    with pytest.raises(InterventionsError, match=r":1: schema_version must be 1"):
        read_interventions(tmp_path)


def test_a_missing_session_is_refused(tmp_path: Path) -> None:
    _write(tmp_path, json.dumps({"schema_version": 1, "kind": "incident"}))
    with pytest.raises(InterventionsError, match=r":1: field 'session' must be str"):
        read_interventions(tmp_path)


def test_duplicate_keys_are_refused(tmp_path: Path) -> None:
    _write(tmp_path, '{"schema_version": 1, "session": "a", "session": "b", "kind": "incident"}')
    with pytest.raises(InterventionsError, match=r":1: duplicate key"):
        read_interventions(tmp_path)


def test_an_echoed_bad_version_is_truncated(tmp_path: Path) -> None:
    _write(tmp_path, _row(schema_version="v" * 500))
    with pytest.raises(InterventionsError) as raised:
        read_interventions(tmp_path)
    assert "v" * 100 not in str(raised.value)


@pytest.mark.parametrize(
    "bad", ["\x1b[31m", "\x00", "\u202e", "\t"], ids=["esc", "nul", "bidi", "tab"]
)
def test_a_control_or_bidi_character_in_a_note_is_refused(tmp_path: Path, bad: str) -> None:
    _write(tmp_path, _row(note=f"a{bad}b"))
    with pytest.raises(InterventionsError, match=r":1: field 'note' holds a control or bidi"):
        read_interventions(tmp_path)


def test_incident_sessions_holds_incident_labels(tmp_path: Path) -> None:
    (tmp_path / "interventions.jsonl").write_text(
        '{"schema_version": 1, "session": "s1", "kind": "incident"}\n'
        '{"schema_version": 1, "session": "s2", "kind": "reversed"}\n'
    )
    assert incident_sessions(tmp_path) == frozenset({"s1"})


def _line_file(root: Path) -> Path:
    return root / "interventions.jsonl"


def test_an_appended_row_reads_back(tmp_path: Path) -> None:
    append_intervention(tmp_path, Intervention("s1", "incident", "paged at 3am"))
    assert read_interventions(tmp_path) == [Intervention("s1", "incident", "paged at 3am")]


def test_kind_and_note_are_written_as_one_sorted_json_line(tmp_path: Path) -> None:
    append_intervention(tmp_path, Intervention("s1", "incident", "paged"))
    assert _line_file(tmp_path).read_text() == (
        '{"kind": "incident", "note": "paged", "schema_version": 1, "session": "s1"}\n'
    )


def test_a_note_is_omitted_from_the_line_when_none(tmp_path: Path) -> None:
    append_intervention(tmp_path, Intervention("s1", "reversed"))
    assert _line_file(tmp_path).read_text() == (
        '{"kind": "reversed", "schema_version": 1, "session": "s1"}\n'
    )


def test_a_duplicate_session_and_kind_returns_false(tmp_path: Path) -> None:
    append_intervention(tmp_path, Intervention("s1", "incident"))
    assert append_intervention(tmp_path, Intervention("s1", "incident", "again")) is False


def test_a_duplicate_session_and_kind_leaves_one_line(tmp_path: Path) -> None:
    append_intervention(tmp_path, Intervention("s1", "incident"))
    append_intervention(tmp_path, Intervention("s1", "incident", "again"))
    assert _line_file(tmp_path).read_text().count("\n") == 1


def test_the_same_session_with_another_kind_appends(tmp_path: Path) -> None:
    append_intervention(tmp_path, Intervention("s1", "incident"))
    append_intervention(tmp_path, Intervention("s1", "reversed"))
    assert [found.kind for found in read_interventions(tmp_path)] == ["incident", "reversed"]


@pytest.mark.parametrize(
    "bad",
    [
        Intervention("../etc", "incident"),
        Intervention("s1", cast(InterventionKind, "oops")),
        Intervention("s1", "incident", "x" * (interventions.MAX_NOTE_CHARS + 1)),
        Intervention("s1", "incident", "a\x1b[31mb"),
    ],
    ids=["session", "kind", "overlong-note", "control-char-note"],
)
def test_an_invalid_row_raises_and_writes_nothing(tmp_path: Path, bad: Intervention) -> None:
    with pytest.raises(InterventionsError):
        append_intervention(tmp_path, bad)
    assert list(tmp_path.iterdir()) == []


def test_a_file_at_the_cap_refuses_and_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = (_row() + "\n").encode()
    _line_file(tmp_path).write_bytes(data)
    monkeypatch.setattr(interventions, "MAX_FILE_BYTES", len(data))
    with pytest.raises(InterventionsError, match=r"would be over"):
        append_intervention(tmp_path, Intervention("s2", "incident"))
    assert _line_file(tmp_path).read_bytes() == data


def test_a_corrupt_file_refuses_and_is_unchanged(tmp_path: Path) -> None:
    data = b"{not json\n"
    _line_file(tmp_path).write_bytes(data)
    with pytest.raises(InterventionsError, match=r"interventions\.jsonl:1: invalid JSON"):
        append_intervention(tmp_path, Intervention("s2", "incident"))
    assert _line_file(tmp_path).read_bytes() == data


def test_a_symlinked_file_is_refused_and_its_target_is_unchanged(tmp_path: Path) -> None:
    real = tmp_path / "real.jsonl"
    real.write_text(_row() + "\n")
    _line_file(tmp_path).symlink_to(real)
    with pytest.raises(InterventionsError, match=r"symlink"):
        append_intervention(tmp_path, Intervention("s2", "incident"))
    assert real.read_text() == _row() + "\n"


def test_a_symlinked_lock_file_is_refused(tmp_path: Path) -> None:
    (tmp_path / ".interventions.lock").symlink_to(tmp_path / "nowhere")
    with pytest.raises(InterventionsError, match=r"symlink"):
        append_intervention(tmp_path, Intervention("s1", "incident"))


def test_a_file_without_a_final_newline_is_refused(tmp_path: Path) -> None:
    data = _row().encode()
    _line_file(tmp_path).write_bytes(data)
    with pytest.raises(InterventionsError, match=r"does not end in a newline"):
        append_intervention(tmp_path, Intervention("s2", "incident"))
    assert _line_file(tmp_path).read_bytes() == data


def test_a_new_file_is_created_with_mode_0o600(tmp_path: Path) -> None:
    append_intervention(tmp_path, Intervention("s1", "incident"))
    assert stat.S_IMODE(_line_file(tmp_path).stat().st_mode) == 0o600


def test_a_non_string_note_raises_interventions_error(tmp_path: Path) -> None:
    with pytest.raises(InterventionsError, match=r"field 'note' must be str"):
        append_intervention(tmp_path, Intervention("s1", "incident", cast(str, 5)))


def test_a_500_character_multibyte_note_is_accepted(tmp_path: Path) -> None:
    note = "é" * interventions.MAX_NOTE_CHARS
    append_intervention(tmp_path, Intervention("s1", "incident", note))
    assert read_interventions(tmp_path) == [Intervention("s1", "incident", note)]


def test_a_501_character_multibyte_note_is_refused(tmp_path: Path) -> None:
    note = "é" * (interventions.MAX_NOTE_CHARS + 1)
    with pytest.raises(InterventionsError, match=r"field 'note' is over"):
        append_intervention(tmp_path, Intervention("s1", "incident", note))


def test_a_row_with_several_faults_names_the_session_first(tmp_path: Path) -> None:
    _write(tmp_path, _row(session="a\n", kind=None))
    with pytest.raises(InterventionsError, match=r":1: field 'session' is not a valid session id"):
        read_interventions(tmp_path)


def test_a_fifo_at_the_file_is_refused_without_hanging(tmp_path: Path) -> None:
    os.mkfifo(_line_file(tmp_path))
    with pytest.raises(InterventionsError, match=r"not a regular file"):
        append_intervention(tmp_path, Intervention("s1", "incident"))


def test_a_fifo_at_the_lock_file_is_refused(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / ".interventions.lock")
    with pytest.raises(InterventionsError, match=r"not a regular file"):
        append_intervention(tmp_path, Intervention("s1", "incident"))


def test_a_directory_at_the_lock_file_is_refused(tmp_path: Path) -> None:
    (tmp_path / ".interventions.lock").mkdir()
    with pytest.raises(InterventionsError, match=r"not a regular file"):
        append_intervention(tmp_path, Intervention("s1", "incident"))


def test_a_file_one_byte_under_the_cap_after_append_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    existing = (_row() + "\n").encode()
    new_line = b'{"kind": "incident", "schema_version": 1, "session": "s2"}\n'
    _line_file(tmp_path).write_bytes(existing)
    monkeypatch.setattr(interventions, "MAX_FILE_BYTES", len(existing) + len(new_line))
    append_intervention(tmp_path, Intervention("s2", "incident"))
    assert _line_file(tmp_path).stat().st_size == len(existing) + len(new_line)


def test_an_append_one_byte_over_the_cap_is_refused_and_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    existing = (_row() + "\n").encode()
    new_line = b'{"kind": "incident", "schema_version": 1, "session": "s2"}\n'
    _line_file(tmp_path).write_bytes(existing)
    monkeypatch.setattr(interventions, "MAX_FILE_BYTES", len(existing) + len(new_line) - 1)
    with pytest.raises(InterventionsError, match=r"would be over"):
        append_intervention(tmp_path, Intervention("s2", "incident"))
    assert _line_file(tmp_path).read_bytes() == existing


def test_no_source_file_holds_a_bidi_or_isolate_character() -> None:
    bidi = re.compile("[\u202a-\u202e\u2066-\u2069]")
    source = Path(__file__).resolve().parents[1] / "src" / "agent_greenflag"
    offenders = [
        str(path) for path in source.rglob("*.py") if bidi.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def _append_from_child(root: Path, session: str) -> None:
    written = append_intervention(root, Intervention(session, "incident"))
    raise SystemExit(0 if written else 3)


def _race(root: Path, sessions: list[str]) -> list[int]:
    context = multiprocessing.get_context("fork")
    procs = [
        context.Process(target=_append_from_child, args=(root, session)) for session in sessions
    ]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(timeout=60)
    return [-1 if proc.exitcode is None else proc.exitcode for proc in procs]


def test_concurrent_appends_of_one_session_and_kind_write_one_row(tmp_path: Path) -> None:
    exitcodes = _race(tmp_path, ["s1"] * 6)
    assert sorted(exitcodes) == [0, 3, 3, 3, 3, 3]


def test_concurrent_appends_of_distinct_sessions_all_land(tmp_path: Path) -> None:
    sessions = [f"s{n}" for n in range(6)]
    _race(tmp_path, sessions)
    assert sorted(found.session for found in read_interventions(tmp_path)) == sessions
