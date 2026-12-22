"""JSONL trace files: one record per line, every line stamped with schema_version.

Schema version 2 keeps a decision and its result apart, so a trace shows the order things happened:

- a decision line holds the call and the verdict, with "kind": "decision" and "result": null;
- a result line, appended when the tool returns, holds "kind": "result", the `seq` of the
  decision it answers, when it was recorded (`ts`) and the `result`.

A reader learns when each result arrived from where its line sits: after how many decisions.
Version 1 lines, which hold the result on the decision line, are still read. Their result's arrival
is unknown, so it counts for every later decision, as it always did.

New trace files are created with mode 0o600, readable by their owner only.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO, TextIO, TypeVar

from agent_greenflag.model import Call, Event, Verdict, terminal_status

SCHEMA_VERSION = 2
LEGACY_SCHEMA_VERSION = 1
TRACE_FILE_MODE = 0o600

T = TypeVar("T")


class TraceFormatError(ValueError):
    """A trace line that cannot be read. The message names the file and the 1-based line."""


def write_events(path: Path, events: Iterable[Event]) -> None:
    """Write events to path as JSONL, replacing any previous content.

    An event whose result_at is set gets its result on a separate result line, placed after the
    first result_at decisions. Any other result stays on the decision line (arrival unknown).
    Raises ValueError when a result_at is not after its own decision or is past the last one.
    """
    # Serialize before opening: a bad value must not leave a truncated or partial file.
    lines = _lines(list(events))
    with _open(path, append=False) as handle:
        handle.writelines(lines)


def append_event(path: Path, event: Event) -> None:
    """Append one decision to the JSONL trace file at path, creating the file if needed.

    A result on the event is written on the decision line (arrival unknown). Pass result None for
    a decision whose result is still to come, and record it later with append_result.
    """
    line = _json_line(event_to_record(event))
    with _open(path, append=True) as handle:
        handle.write(line)


def append_result(
    path: Path,
    event: Event,
    result: object,
    ts: str,
    *,
    outcome: str = "unknown",
    validation: str = "unchecked",
) -> None:
    """Append a result line answering the decision `event`, recorded at ts.

    The caller holds the session lock and has checked that the decision awaits a result.
    Raises ValueError (TypeError from json) when result is not JSON serializable; nothing is
    written then.
    """
    line = _json_line(_result_record(event.session, event.seq, ts, result, outcome, validation))
    with _open(path, append=True) as handle:
        handle.write(line)


def read_events(path: Path) -> list[Event]:
    """Read every decision in a JSONL trace file, each with its result and when it arrived.

    Raises TraceFormatError on the first bad line, including a result line that answers no
    earlier decision or answers one that already has a result.
    """
    return TraceReader(path).read()


class TraceReader:
    """Reads one trace file again and again, parsing only the lines appended since last time.

    The gate appends to traces and never rewrites them, so a long session costs one parse per new
    line instead of one per line per call. When the file was replaced, shrank, or its last line
    read no longer matches, the reader starts over from the top, so a rewritten file is never
    mixed with stale events. Not thread safe: hold the session's lock around read.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._reset(None)

    def _reset(self, identity: tuple[int, int] | None) -> None:
        self._identity = identity
        self._offset = 0
        self._last_line = b""
        self._line_number = 0
        self._events: list[Event] = []
        self._index_of: dict[tuple[str, int], int] = {}

    def read(self) -> list[Event]:
        """Every event in the file now. Raises OSError and TraceFormatError like read_events."""
        with self._path.open("rb") as handle:
            stat = os.fstat(handle.fileno())
            identity = (stat.st_dev, stat.st_ino)
            if (
                identity != self._identity
                or stat.st_size < self._offset
                or not self._unchanged(handle)
            ):
                self._reset(identity)
            handle.seek(self._offset)
            fresh = handle.read()
        self._consume(fresh)
        return list(self._events)

    def _unchanged(self, handle: BinaryIO) -> bool:
        if not self._last_line:
            return True
        handle.seek(self._offset - len(self._last_line))
        return handle.read(len(self._last_line)) == self._last_line

    def _consume(self, data: bytes) -> None:
        # Work on copies, so a bad line leaves the reader where it was and the next read retries.
        events = list(self._events)
        index_of = dict(self._index_of)
        number = self._line_number
        offset = self._offset
        last = self._last_line
        for raw in _lines_of(data):
            number += 1
            _fold_one(events, index_of, _from_raw_line(self._path, number, raw))
            offset += len(raw)
            last = raw
        self._events, self._index_of = events, index_of
        self._line_number, self._offset, self._last_line = number, offset, last


def event_to_record(event: Event) -> dict[str, object]:
    """Return the JSON-ready decision record for one event, with schema_version on it.

    The result is on the record only when its arrival is unknown (result_at None); otherwise it
    belongs on a result line.
    """
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "decision",
        **({"identity": event.identity} if event.identity else {}),
        **({"input_error": event.input_error} if event.input_error else {}),
        **(
            {"outcome": event.outcome}
            if event.result_at is None and event.outcome != "unknown"
            else {}
        ),
        **({"invocation_id": event.invocation_id} if event.invocation_id is not None else {}),
        "session": event.session,
        "seq": event.seq,
        "ts": event.ts,
        "tool": event.call.tool,
        "args": dict(event.call.args),
        "result": event.result if event.result_at is None else None,
        "verdict": {"allowed": event.verdict.allowed, "reason": event.verdict.reason},
        "rule_ids": list(event.verdict.rule_ids),
    }


def event_from_record(record: Mapping[str, object], where: str) -> Event:
    """Build an event from one parsed decision record. where ("file:line") prefixes every error.

    Raises TraceFormatError for a result record: read a whole trace with read_events.
    """
    parsed = _record(record, where)
    if not isinstance(parsed, Event):
        raise TraceFormatError(f"{where}: a result line is not a decision")
    return parsed


def _open(path: Path, *, append: bool) -> TextIO:
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
    fd = os.open(path, flags, TRACE_FILE_MODE)
    return os.fdopen(fd, "a" if append else "w", encoding="utf-8")


def _lines(events: Sequence[Event]) -> list[str]:
    answered_after: dict[int, list[Event]] = {}
    for position, event in enumerate(events):
        if event.result_at is None:
            continue
        if not position < event.result_at <= len(events):
            raise ValueError(
                f"event seq {event.seq}: result_at {event.result_at} must be after its own "
                f"decision and at most {len(events)}"
            )
        answered_after.setdefault(event.result_at, []).append(event)
    lines: list[str] = []
    for position, event in enumerate(events):
        lines.append(_json_line(event_to_record(event)))
        for answered in answered_after.get(position + 1, []):
            record = _result_record(
                answered.session,
                answered.seq,
                answered.result_ts,
                answered.result,
                answered.outcome,
                answered.validation,
            )
            lines.append(_json_line(record))
    return lines


def _result_record(
    session: str, seq: int, ts: str, result: object, outcome: str, validation: str
) -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "result",
        **({"validation": validation} if validation != "unchecked" else {}),
        "outcome": terminal_status(outcome),
        "session": session,
        "seq": seq,
        "ts": ts,
        "result": result,
    }


def _json_line(record: Mapping[str, object]) -> str:
    return json.dumps(record) + "\n"


@dataclass(frozen=True, slots=True)
class _Answer:
    """A parsed result line: the decision it answers, when it was recorded, and the value."""

    where: str
    session: str
    seq: int
    ts: str
    result: object
    outcome: str
    validation: str


def _lines_of(data: bytes) -> list[bytes]:
    """Split on newlines only, as iterating a binary file does, keeping each line's ending."""
    parts = data.split(b"\n")
    lines = [part + b"\n" for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def _fold_one(
    events: list[Event], index_of: dict[tuple[str, int], int], record: Event | _Answer
) -> None:
    """Add one parsed line: a decision is appended, a result is attached to its decision."""
    if isinstance(record, Event):
        index_of[(record.session, record.seq)] = len(events)
        events.append(record)
        return
    index = index_of.get((record.session, record.seq))
    if index is None:
        raise TraceFormatError(
            f"{record.where}: result for seq {record.seq} answers no earlier decision"
        )
    target = events[index]
    if target.completed:
        raise TraceFormatError(f"{record.where}: decision seq {record.seq} already has a result")
    events[index] = replace(
        target,
        outcome=record.outcome,
        validation=record.validation,
        result=record.result,
        result_at=len(events),
        result_ts=record.ts,
    )


def _from_raw_line(path: Path, number: int, raw: bytes) -> Event | _Answer:
    where = f"{path}:{number}"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as err:
        raise TraceFormatError(f"{where}: invalid UTF-8") from err
    try:
        parsed: object = json.loads(text)
    except json.JSONDecodeError as err:
        raise TraceFormatError(f"{where}: invalid JSON") from err
    if not isinstance(parsed, dict):
        raise TraceFormatError(f"{where}: expected a JSON object")
    return _record(parsed, where)


def _record(record: Mapping[str, object], where: str) -> Event | _Answer:
    version = record.get("schema_version")
    if type(version) is not int or version not in (LEGACY_SCHEMA_VERSION, SCHEMA_VERSION):
        raise TraceFormatError(
            f"{where}: schema_version must be {LEGACY_SCHEMA_VERSION} or {SCHEMA_VERSION}, "
            f"got {version!r}"
        )
    if "result" not in record:
        raise TraceFormatError(f"{where}: field 'result' is missing")
    kind = "decision" if version == LEGACY_SCHEMA_VERSION else record.get("kind")
    outcome = record.get("outcome", "unknown")
    if kind != "decision" or outcome != "pending":
        try:
            outcome = terminal_status(outcome)
        except ValueError as exc:
            raise TraceFormatError(f"{where}: {exc}") from exc
    if kind == "result":
        validation = (
            _get(record, where, "validation", str) if "validation" in record else "unchecked"
        )
        if validation not in ("unchecked", "valid", "invalid"):
            raise TraceFormatError(f"{where}: invalid validation status")
        return _Answer(
            validation=validation,
            where=where,
            outcome=outcome,
            session=_get(record, where, "session", str),
            seq=_get(record, where, "seq", int),
            ts=_get(record, where, "ts", str),
            result=record["result"],
        )
    if kind != "decision":
        raise TraceFormatError(f"{where}: field 'kind' must be 'decision' or 'result'")
    verdict = _get(record, where, "verdict", dict)
    invocation_id = _get(record, where, "invocation_id", str) if "invocation_id" in record else None
    if invocation_id == "":
        raise TraceFormatError(f"{where}: empty invocation_id")
    return Event(
        session=_get(record, where, "session", str),
        seq=_get(record, where, "seq", int),
        ts=_get(record, where, "ts", str),
        outcome=outcome,
        invocation_id=invocation_id,
        identity=_get(record, where, "identity", str) if "identity" in record else "",
        input_error=_get(record, where, "input_error", str) if "input_error" in record else "",
        call=Call(
            tool=_get(record, where, "tool", str),
            args=_get(record, where, "args", dict),
        ),
        result=record["result"],
        verdict=Verdict(
            allowed=_get(verdict, where, "allowed", bool),
            rule_ids=_strings(record, where, "rule_ids"),
            reason=_get(verdict, where, "reason", str),
        ),
    )


def _get(record: Mapping[str, object], where: str, key: str, kind: type[T]) -> T:
    value = record.get(key)
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise TraceFormatError(f"{where}: field {key!r} must be {kind.__name__}")
    return value


def _strings(record: Mapping[str, object], where: str, key: str) -> tuple[str, ...]:
    items = _get(record, where, key, list)
    strings = tuple(item for item in items if isinstance(item, str))
    if len(strings) != len(items):
        raise TraceFormatError(f"{where}: field {key!r} must hold only strings")
    return strings
