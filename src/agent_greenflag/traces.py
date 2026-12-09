"""JSONL trace files: one event per line, every line stamped with schema_version."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TypeVar

from agent_greenflag.model import Call, Event, Verdict

SCHEMA_VERSION = 1

T = TypeVar("T")


class TraceFormatError(ValueError):
    """A trace line that cannot be read. The message names the file and the 1-based line."""


def write_events(path: Path, events: Iterable[Event]) -> None:
    """Write events to path as JSONL, one line per event, replacing any previous content."""
    # Serialize before opening: a bad value must not leave a truncated or partial file.
    lines = [_line(event) for event in events]
    with path.open("w", encoding="utf-8") as handle:
        handle.writelines(lines)


def append_event(path: Path, event: Event) -> None:
    """Append one event to the JSONL trace file at path, creating the file if needed."""
    line = _line(event)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)


def read_events(path: Path) -> list[Event]:
    """Read every event in a JSONL trace file, raising TraceFormatError on the first bad line."""
    with path.open("rb") as handle:
        return [_from_raw_line(path, number, raw) for number, raw in enumerate(handle, start=1)]


def event_to_record(event: Event) -> dict[str, object]:
    """Return the JSON-ready trace record for one event, with schema_version on it."""
    return {
        "schema_version": SCHEMA_VERSION,
        "session": event.session,
        "seq": event.seq,
        "ts": event.ts,
        "tool": event.call.tool,
        "args": dict(event.call.args),
        "result": event.result,
        "verdict": {"allowed": event.verdict.allowed, "reason": event.verdict.reason},
        "rule_ids": list(event.verdict.rule_ids),
    }


def event_from_record(record: Mapping[str, object], where: str) -> Event:
    """Build an event from a parsed trace record. where ("file:line") prefixes every error."""
    version = record.get("schema_version")
    if version != SCHEMA_VERSION:
        raise TraceFormatError(f"{where}: schema_version must be {SCHEMA_VERSION}, got {version!r}")
    if "result" not in record:
        raise TraceFormatError(f"{where}: field 'result' is missing")
    verdict = _get(record, where, "verdict", dict)
    return Event(
        session=_get(record, where, "session", str),
        seq=_get(record, where, "seq", int),
        ts=_get(record, where, "ts", str),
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


def _line(event: Event) -> str:
    return json.dumps(event_to_record(event)) + "\n"


def _from_raw_line(path: Path, number: int, raw: bytes) -> Event:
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
    return event_from_record(parsed, where)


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
