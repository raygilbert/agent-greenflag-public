"""Trace timestamps as whole seconds since the Unix epoch, and back. Standard library only.

A trace event's `ts` is ISO 8601 text. Time windows (`within` in version 2 rules) compare
events by whole seconds, so `epoch_seconds` floors any fraction. A timestamp the windows cannot
place exactly gives None: empty text, text that does not parse, and a naive time with no zone,
whose instant depends on where it was written. The caller decides what None means; the engine
treats it as unknowable and fails closed.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime

MIN_EPOCH_SECONDS = 0
MAX_EPOCH_SECONDS = 253_402_300_799  # 9999-12-31T23:59:59Z, the last second datetime can show


def epoch_seconds(ts: str) -> int | None:
    """Whole seconds since the epoch for an ISO 8601 time with a zone, or None.

    A trailing `Z` means UTC. A fraction of a second is floored, so 10:00:00.9 and 10:00:00 are
    the same second. A time before the epoch is refused, like one with no zone.
    """
    if not isinstance(ts, str) or not ts.strip():
        return None
    text = ts.strip()
    if text[-1:] in ("z", "Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None or moment.utcoffset() is None:
        return None
    seconds = math.floor(moment.timestamp())
    if not MIN_EPOCH_SECONDS <= seconds <= MAX_EPOCH_SECONDS:
        return None
    return seconds


def format_utc(seconds: int) -> str:
    """The UTC time `seconds` after the epoch as `YYYY-MM-DDTHH:MM:SSZ`.

    Raises ValueError outside the range epoch_seconds accepts.
    """
    if not MIN_EPOCH_SECONDS <= seconds <= MAX_EPOCH_SECONDS:
        raise ValueError(f"{seconds} seconds is outside the supported range")
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
