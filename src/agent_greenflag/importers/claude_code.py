"""Claude Code transcript importer: a session transcript (JSONL) becomes a agent-greenflag trace.

Each assistant `tool_use` block becomes one trace event, in file order (seq 0, 1, 2, ...). Its
`tool_result` block, found by tool_use id in a later user line, becomes the event's result as
text. The call is built with agent_greenflag.tool_mapping, the same mapping the live hook uses.

Verdicts: an imported event carries the verdict `allowed`, with no rule ids. The calls already
ran in the past, so the gate never decided them. Replay re-decides every event with the rules,
so the recorded verdict feeds no decision. A tool_use with no matching tool_result (for example
an interrupted call) keeps result None.

Fail closed. The importer raises ImportError_ and writes nothing for:
- a symlink, an unreadable file, bytes that are not UTF-8, a line that is not a JSON object,
  nesting past the recursion limit, a number past the integer digit limit (ValueError), or a line
  longer than MAX_LINE_BYTES;
- a file with no message lines (so a plain text file is not a transcript);
- a sessionId that is not a session id, or that changes within the file. With no sessionId at
  all, the file stem is the session id and must pass SESSION_ID_PATTERN;
- a tool_use with a missing or non-string id, name, or input, or a repeated id whose call
  differs from the first;
- a tool_result with no earlier tool_use of that id, or a second result for one id that differs
  from the first.

Only conversation records are read: a record whose `type` is set to anything but `assistant` or
`user` (such as `api-request-blob`, a stored copy of an API request) is skipped, because it
repeats calls that already appear in the conversation. A record with no `type` is read.

Exact repeats are skipped. Claude Code can write the same tool_use or tool_result line more than
once in one transcript; a repeat that matches the first copy adds no call, so it is dropped
rather than refusing the whole session. A repeat that differs is still refused, because the
importer cannot tell which copy ran.

- a tool_use whose tool_input the mapping refuses (an unknown key for a mapped tool), because
  the live hook would deny that call too.

Known limits. Only text is kept from a tool_result: text blocks are joined with a newline and
other block types are dropped. is_error is not kept. Lines with a timestamp keep it as ts, other
lines store ts as "". Blank lines are skipped. A transcript is read whole into memory, so the
line cap bounds each line only, not the file. Unmapped tools pass through raw, as the hook does,
so a rule must name them as Claude Code names them (for example `Grep`).

write_imported_trace writes the trace with a temp file and an atomic link. An existing trace
for the same session is never replaced. Replay reads only `*.jsonl`, so the temp file is never
read as a trace.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from agent_greenflag.model import IMPORTED_REASON, Call, Event, Verdict
from agent_greenflag.tool_mapping import CallShapeError, call_for_tool
from agent_greenflag.traces import event_to_record, write_events
from agent_greenflag.workspace import SESSION_ID_PATTERN, SymlinkError, refuse_symlink

MAX_LINE_BYTES = 8 << 20
# Record types that hold the conversation itself. Claude Code also writes other records with a
# message in them, such as `api-request-blob`, a copy of the history sent with one API request;
# reading those would count every earlier call again.
CONVERSATION_TYPES = frozenset({"assistant", "user"})
IMPORTED_VERDICT = Verdict(allowed=True, rule_ids=(), reason=IMPORTED_REASON)


class ImportError_(Exception):
    """A transcript cannot be imported. The message names the file, and the line if known."""


@dataclass(frozen=True, slots=True)
class Transcript:
    """One session read from a transcript: its id and its events in seq order."""

    session: str
    events: tuple[Event, ...]


@dataclass(slots=True)
class _ToolUse:
    """A tool_use line, kept until its tool_result arrives (result None if it never does)."""

    tool_use_id: str
    ts: str
    call: Call
    result: object = None


def import_transcript(src: Path) -> list[dict[str, object]]:
    """Read a transcript and return its trace records, one per tool call, in seq order.

    Each record is the JSON-ready trace line (see agent_greenflag.traces.event_to_record). Raises
    ImportError_ on any problem and returns nothing.
    """
    return [event_to_record(event) for event in read_transcript(src).events]


def read_transcript(src: Path) -> Transcript:
    """Read and validate a transcript file. Raises ImportError_ on any problem."""
    refuse_transcript_symlink(src)
    uses: dict[str, _ToolUse] = {}
    ordered: list[_ToolUse] = []
    session: str | None = None
    message_lines = 0
    try:
        fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ImportError_(f"{src}: not a regular file")
            for number, raw in _numbered_lines(src, handle):
                where = f"{src}:{number}"
                if not raw.strip():
                    continue
                record = _parse_object(raw, where)
                session = _take_session(record, where, session)
                message = record.get("message")
                if not isinstance(message, dict) or not _is_conversation(record):
                    continue
                message_lines += 1
                _take_blocks(message, record, where, uses, ordered)
    except OSError as err:
        raise ImportError_(f"{src}: cannot read: {err.strerror or type(err).__name__}") from err
    if message_lines == 0:
        raise ImportError_(f"{src}: not a Claude Code transcript: no message lines")
    if session is None:
        session = _session_from_name(src)
    events = tuple(
        Event(
            session=session,
            seq=seq,
            ts=use.ts,
            call=use.call,
            result=use.result,
            verdict=IMPORTED_VERDICT,
        )
        for seq, use in enumerate(ordered)
    )
    return Transcript(session=session, events=events)


def write_imported_trace(src: Path, traces: Path) -> Path:
    """Import a transcript into traces/<session>.jsonl and return that path.

    Nothing is written when the transcript is refused. An existing trace for the same session is
    never replaced: the write fails with ImportError_.
    """
    transcript = read_transcript(src)
    destination = traces / f"{transcript.session}.jsonl"
    try:
        refuse_symlink(destination)
    except SymlinkError as err:
        raise ImportError_(f"{destination}: refusing to write through a symlink") from err
    try:
        traces.mkdir(parents=True, exist_ok=True)
    except OSError as err:
        raise ImportError_(f"{traces}: cannot create trace folder: {err.strerror}") from err
    _publish_new_file(destination, transcript.events)
    return destination


def refuse_transcript_symlink(src: Path) -> None:
    """Raise ImportError_ when src is a symbolic link (dangling too)."""
    try:
        refuse_symlink(src)
    except SymlinkError as err:
        raise ImportError_(f"{src}: refusing symlinked transcript") from err


def _publish_new_file(destination: Path, events: Sequence[Event]) -> None:
    """Write events to a temp file in the same folder, then link it to destination.

    os.link fails when destination exists, so an existing trace is never replaced. A reader sees
    either no file or the whole file, never a partial one. Every OS error, including a failure to
    create the temp file, is raised as ImportError_ naming the trace folder.
    """
    folder = destination.parent
    temp: Path | None = None
    try:
        fd, name = tempfile.mkstemp(dir=folder, prefix=".import-", suffix=".tmp")
        temp = Path(name)
        os.close(fd)
        write_events(temp, events)
        os.link(temp, destination)
    except FileExistsError as err:
        raise ImportError_(
            f"{destination}: a trace for this session already exists, not replaced"
        ) from err
    except OSError as err:
        raise ImportError_(f"{folder}: cannot write trace: {_reason(err)}") from err
    except (RecursionError, ValueError) as err:
        raise ImportError_(f"{folder}: cannot write trace: {err}") from err
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def _reason(err: OSError) -> str:
    return err.strerror if err.strerror else type(err).__name__


def _numbered_lines(src: Path, handle: BinaryIO) -> Iterator[tuple[int, bytes]]:
    number = 0
    while True:
        raw = handle.readline(MAX_LINE_BYTES + 1)
        if not raw:
            return
        number += 1
        if len(raw) > MAX_LINE_BYTES:
            raise ImportError_(f"{src}:{number}: line longer than {MAX_LINE_BYTES} bytes")
        yield number, raw


def _parse_object(raw: bytes, where: str) -> dict[str, object]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as err:
        raise ImportError_(f"{where}: not valid UTF-8") from err
    try:
        parsed: object = json.loads(text)
    except RecursionError as err:
        raise ImportError_(f"{where}: nested too deeply") from err
    except ValueError as err:
        # json.JSONDecodeError, or a number past the integer digit limit.
        raise ImportError_(f"{where}: not valid JSON") from err
    if not isinstance(parsed, dict):
        raise ImportError_(f"{where}: expected a JSON object")
    return parsed


def _take_session(record: Mapping[str, object], where: str, seen: str | None) -> str | None:
    if "sessionId" not in record:
        return seen
    value = record["sessionId"]
    if not isinstance(value, str) or SESSION_ID_PATTERN.fullmatch(value) is None:
        raise ImportError_(f"{where}: sessionId must be 1 to 64 letters, digits, '_' or '-'")
    if seen is not None and seen != value:
        raise ImportError_(
            f"{where}: sessionId {value!r} differs from {seen!r} earlier in the file"
        )
    return value


def _session_from_name(src: Path) -> str:
    stem = src.stem
    if SESSION_ID_PATTERN.fullmatch(stem) is None:
        raise ImportError_(
            f"{src}: no sessionId in the file, and the file name is not a session id"
        )
    return stem


def _is_conversation(record: Mapping[str, object]) -> bool:
    """A record with no type is read too, so a hand-made transcript without types still imports."""
    kind = record.get("type")
    return kind is None or kind in CONVERSATION_TYPES


def _take_blocks(
    message: Mapping[str, object],
    record: Mapping[str, object],
    where: str,
    uses: dict[str, _ToolUse],
    ordered: list[_ToolUse],
) -> None:
    content = message.get("content")
    if not isinstance(content, list):
        return
    ts = _timestamp(record, where)
    for block in content:
        if not isinstance(block, dict):
            raise ImportError_(f"{where}: content block must be a JSON object")
        kind = block.get("type")
        if kind == "tool_use":
            _add_tool_use(block, ts, where, uses, ordered)
        elif kind == "tool_result":
            _set_tool_result(block, where, uses)


def _add_tool_use(
    block: Mapping[str, object],
    ts: str,
    where: str,
    uses: dict[str, _ToolUse],
    ordered: list[_ToolUse],
) -> None:
    tool_use_id = block.get("id")
    name = block.get("name")
    tool_input = block.get("input")
    if not isinstance(tool_use_id, str) or not tool_use_id:
        raise ImportError_(f"{where}: tool_use id must be a non-empty string")
    if not isinstance(name, str) or not name:
        raise ImportError_(f"{where}: tool_use name must be a non-empty string")
    if not isinstance(tool_input, dict):
        raise ImportError_(f"{where}: tool_use input must be a JSON object")
    try:
        call = call_for_tool(name, tool_input)
    except CallShapeError as err:
        raise ImportError_(f"{where}: {err}") from err
    if tool_use_id in uses:
        if uses[tool_use_id].call == call:
            return
        raise ImportError_(f"{where}: duplicate tool_use id {tool_use_id!r} with a different call")
    use = _ToolUse(tool_use_id=tool_use_id, ts=ts, call=call)
    uses[tool_use_id] = use
    ordered.append(use)


def _set_tool_result(block: Mapping[str, object], where: str, uses: dict[str, _ToolUse]) -> None:
    tool_use_id = block.get("tool_use_id")
    if not isinstance(tool_use_id, str) or tool_use_id not in uses:
        raise ImportError_(f"{where}: tool_result has no earlier tool_use with that id")
    use = uses[tool_use_id]
    text = _result_text(block.get("content"), where)
    if use.result is not None:
        if use.result == text:
            return
        raise ImportError_(
            f"{where}: second tool_result for tool_use id {tool_use_id!r} with different content"
        )
    use.result = text


def _result_text(content: object, where: str) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        raise ImportError_(f"{where}: tool_result content must be text or a list of blocks")
    texts = [
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]
    return "\n".join(str(text) for text in texts)


def _timestamp(record: Mapping[str, object], where: str) -> str:
    value = record.get("timestamp", "")
    if not isinstance(value, str):
        raise ImportError_(f"{where}: timestamp must be a string")
    return value
