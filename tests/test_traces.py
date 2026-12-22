"""STORY-003 (AC4): trace lines round-trip, name file and line on error, carry schema_version."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.traces import (
    SCHEMA_VERSION,
    TraceFormatError,
    append_event,
    event_to_record,
    read_events,
    write_events,
)


def _event(seq: int = 0) -> Event:
    return Event(
        session="s1",
        seq=seq,
        ts="2026-12-03T09:00:00Z",
        call=Call(tool="refund", args={"order": "1042"}),
        result={"ok": True},
        verdict=Verdict(allowed=False, rule_ids=("refund-needs-terms",), reason="no terms"),
    )


def _encode(record: dict[str, object]) -> bytes:
    return (json.dumps(record) + "\n").encode("utf-8")


GOOD_RECORD: dict[str, object] = event_to_record(_event())


def _with(**changes: object) -> dict[str, object]:
    return {**GOOD_RECORD, **changes}


def _without(key: str) -> dict[str, object]:
    return {k: v for k, v in GOOD_RECORD.items() if k != key}


def test_write_then_read_gives_equal_events(tmp_path: Path) -> None:
    path = tmp_path / "s1.jsonl"
    events = [_event(0), _event(1)]
    write_events(path, events)
    assert read_events(path) == events


def test_a_malformed_line_error_names_file_and_line(tmp_path: Path) -> None:
    path = tmp_path / "s1.jsonl"
    write_events(path, [_event()])
    with path.open("a", encoding="utf-8") as handle:
        handle.write("not json\n")
    with pytest.raises(TraceFormatError, match=r"s1\.jsonl:2: invalid JSON"):
        read_events(path)


def test_every_line_carries_schema_version(tmp_path: Path) -> None:
    path = tmp_path / "s1.jsonl"
    write_events(path, [_event(0), _event(1)])
    lines = path.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["schema_version"] for line in lines] == [
        SCHEMA_VERSION,
        SCHEMA_VERSION,
    ]


def test_append_adds_a_line_after_the_existing_ones(tmp_path: Path) -> None:
    path = tmp_path / "s1.jsonl"
    write_events(path, [_event(0)])
    append_event(path, _event(1))
    assert [event.seq for event in read_events(path)] == [0, 1]


BAD_LINES = [
    pytest.param(
        _encode(_without("schema_version")),
        r"schema_version must be 1 or 2, got None",
        id="no-version",
    ),
    pytest.param(
        _encode(_with(schema_version=3)),
        r"schema_version must be 1 or 2, got 3",
        id="wrong-version",
    ),
    pytest.param(b"[1, 2]\n", r"expected a JSON object", id="not-an-object"),
    pytest.param(_encode(_without("result")), r"field 'result' is missing", id="no-result"),
    pytest.param(_encode(_with(seq="zero")), r"field 'seq' must be int", id="wrong-type"),
    pytest.param(_encode(_with(seq=True)), r"field 'seq' must be int", id="bool-is-not-int"),
    pytest.param(
        _encode(_with(rule_ids=[1])),
        r"field 'rule_ids' must hold only strings",
        id="non-string-rule-id",
    ),
    pytest.param(b"\n", r"invalid JSON", id="blank-line"),
    pytest.param(b"\xff\xfe\n", r"invalid UTF-8", id="not-utf8"),
]


@pytest.mark.parametrize(("bad_line", "message"), BAD_LINES)
def test_a_bad_line_error_names_file_line_and_field(
    tmp_path: Path, bad_line: bytes, message: str
) -> None:
    path = tmp_path / "s1.jsonl"
    path.write_bytes(_encode(event_to_record(_event())) + bad_line)
    with pytest.raises(TraceFormatError, match=r"s1\.jsonl:2: " + message):
        read_events(path)


def test_equal_calls_hash_equal() -> None:
    assert hash(Call(tool="t", args={"a": 1})) == hash(Call(tool="t", args={"a": 1}))


def test_equal_verdicts_hash_equal() -> None:
    verdict = Verdict(allowed=True, rule_ids=("r",), reason="ok")
    assert hash(verdict) == hash(Verdict(allowed=True, rule_ids=("r",), reason="ok"))


def test_equal_events_hash_equal() -> None:
    assert hash(_event()) == hash(_event())


def test_a_set_keeps_one_copy_of_equal_events() -> None:
    assert len({_event(0), _event(0), _event(1)}) == 2


def test_a_bad_value_leaves_an_existing_trace_file_untouched(tmp_path: Path) -> None:
    path = tmp_path / "s1.jsonl"
    path.write_text("previous\n", encoding="utf-8")
    unserializable = Event(
        session="s1",
        seq=1,
        ts="2026-12-03T09:00:00Z",
        call=Call(tool="refund", args={"ids": {1, 2}}),
        result=None,
        verdict=Verdict(allowed=True, rule_ids=(), reason="ok"),
    )
    with pytest.raises(TypeError):
        write_events(path, [_event(0), unserializable])
    assert path.read_text(encoding="utf-8") == "previous\n"
