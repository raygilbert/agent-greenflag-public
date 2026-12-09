"""interventions.jsonl: which sessions a person flagged, one JSON object per line.

Line format: {"schema_version": 1, "session": "<id>", "kind": "incident|reversed|overridden",
"note": "<optional text>"}. The file sits at the workspace root and is untrusted: it is size
capped, symlinks are refused, and any bad line fails the whole read with file:line. Rows are
appended one at a time under an exclusive lock; the same rules check a row before it is written.
"""

from __future__ import annotations

import json
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypeGuard, get_args

from agent_greenflag.workspace import (
    INTERVENTIONS_FILE,
    SESSION_ID_PATTERN,
    SymlinkError,
    UnreadableFileError,
    append_line,
    exclusive_lock,
    open_regular_file,
    parse_json_object,
    refuse_symlink,
)

SCHEMA_VERSION = 1
FILE_NAME = INTERVENTIONS_FILE
INTERVENTIONS_LOCK = ".interventions.lock"
MAX_FILE_BYTES = 1_000_000
MAX_NOTE_CHARS = 500

InterventionKind = Literal["incident", "reversed", "overridden"]
KINDS: tuple[str, ...] = get_args(InterventionKind)

# C0 and C1 controls (tab included), and bidi embeddings, overrides and isolates.
_FORBIDDEN_NOTE_CHARS = re.compile("[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_ECHO_CHARS = 40


class InterventionsError(ValueError):
    """interventions.jsonl cannot be read or written. The message names the file, plus the line
    if any."""


@dataclass(frozen=True, slots=True)
class Intervention:
    """One person's flag on a session."""

    session: str
    kind: InterventionKind
    note: str | None = None


def read_interventions(root: Path) -> list[Intervention]:
    """Read interventions.jsonl under root. A missing file reads as empty; anything bad raises."""
    path = root / FILE_NAME
    try:
        refuse_symlink(path)
        if not path.exists():
            return []
        data = open_regular_file(path, MAX_FILE_BYTES)
    except (SymlinkError, UnreadableFileError) as err:
        raise InterventionsError(str(err)) from err
    return [
        _from_record(parse_json_object(raw, f"{path}:{number}", InterventionsError), path, number)
        for number, raw in enumerate(data.splitlines(), start=1)
        if raw.strip()
    ]


def append_intervention(root: Path, intervention: Intervention) -> bool:
    """Append one row to root's interventions.jsonl. Return True if written, False if a no-op.

    False means the same session and kind already have a row, so nothing is written and the
    file is unchanged. Invalid input raises before any file is touched. Under an exclusive lock
    on .interventions.lock the existing rows are read (a corrupt or symlinked file raises and is
    never repaired), then a result over MAX_FILE_BYTES raises, else one line is appended.
    Raises InterventionsError on any failure.
    """
    path = root / FILE_NAME
    checked = _from_fields(intervention.session, intervention.kind, intervention.note, str(path))
    line = (json.dumps(_record(checked), sort_keys=True) + "\n").encode("utf-8")
    try:
        refuse_symlink(path)
        _check_lock_file(root / INTERVENTIONS_LOCK)
        with exclusive_lock(root / INTERVENTIONS_LOCK):
            return _append_locked(root, path, checked, line)
    except SymlinkError as err:
        raise InterventionsError(str(err)) from err
    except OSError as err:
        raise InterventionsError(f"cannot write {FILE_NAME}: {err.strerror or 'os error'}") from err


def list_interventions(root: Path) -> list[Intervention]:
    """Every row of root's interventions.jsonl, in file order. A missing file lists as empty.

    This is the one reader entry point for other modules (arch rule 9). Do not inline it.
    """
    return read_interventions(root)


def incident_sessions(root: Path) -> frozenset[str]:
    """The ids of the sessions a person labelled an incident. The one rule for "is an incident"."""
    return frozenset(
        found.session for found in read_interventions(root) if found.kind == "incident"
    )


def _check_lock_file(lock: Path) -> None:
    """Refuse a symlink or a non-regular lock file before locking.

    A FIFO at the lock path would otherwise open and take the lock without error.
    """
    refuse_symlink(lock)
    if lock.exists() and not stat.S_ISREG(lock.stat().st_mode):
        raise InterventionsError(f"{lock}: not a regular file")


def _append_locked(root: Path, path: Path, checked: Intervention, line: bytes) -> bool:
    if any(
        (found.session, found.kind) == (checked.session, checked.kind)
        for found in read_interventions(root)
    ):
        return False
    size = path.stat().st_size if path.exists() else 0
    if size + len(line) > MAX_FILE_BYTES:
        raise InterventionsError(f"{path}: file would be over {MAX_FILE_BYTES} bytes")
    append_line(path, line, InterventionsError)
    return True


def _record(item: Intervention) -> dict[str, object]:
    record: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "session": item.session,
        "kind": item.kind,
    }
    if item.note is not None:
        record["note"] = item.note
    return record


def is_kind(value: str) -> TypeGuard[InterventionKind]:
    return value in KINDS


def _from_record(record: Mapping[str, object], path: Path, number: int) -> Intervention:
    where = f"{path}:{number}"
    version = record.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise InterventionsError(
            f"{where}: schema_version must be {SCHEMA_VERSION}, got {_echo(version)}"
        )
    return _from_fields(record.get("session"), record.get("kind"), record.get("note"), where)


def _from_fields(session: object, kind: object, note: object, where: str) -> Intervention:
    """The one set of rules for a row, applied when reading and when writing.

    Checks run in a fixed order (session, kind, note), so a row with several faults names the
    first one. Any value of the wrong type raises InterventionsError, never TypeError.
    """
    text_session = _text(session, where, "session")
    if not SESSION_ID_PATTERN.fullmatch(text_session):
        raise InterventionsError(f"{where}: field 'session' is not a valid session id")
    text_kind = _text(kind, where, "kind")
    if not is_kind(text_kind):
        raise InterventionsError(f"{where}: field 'kind' must be one of {', '.join(KINDS)}")
    text_note = None if note is None else _text(note, where, "note")
    if text_note is not None:
        _check_note(text_note, where)
    return Intervention(session=text_session, kind=text_kind, note=text_note)


def _check_note(note: str, where: str) -> None:
    if len(note) > MAX_NOTE_CHARS:
        raise InterventionsError(f"{where}: field 'note' is over {MAX_NOTE_CHARS} characters")
    if _FORBIDDEN_NOTE_CHARS.search(note):
        raise InterventionsError(f"{where}: field 'note' holds a control or bidi character")


def _echo(value: object) -> str:
    text = repr(value)
    return text if len(text) <= _ECHO_CHARS else text[:_ECHO_CHARS] + "..."


def _text(value: object, where: str, key: str) -> str:
    if not isinstance(value, str):
        raise InterventionsError(f"{where}: field {key!r} must be str")
    return value
