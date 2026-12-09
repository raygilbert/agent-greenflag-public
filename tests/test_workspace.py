"""open_regular_file: the one reader for user-supplied config files."""

from __future__ import annotations

import fcntl
import os
from pathlib import Path

import pytest

from agent_greenflag import workspace
from agent_greenflag.workspace import (
    SymlinkError,
    UnreadableFileError,
    append_line,
    exclusive_lock,
    open_regular_file,
)


class _Refused(Exception):
    """The error class a caller passes to append_line in these tests."""


def _reason(path: Path, limit: int = 100) -> str:
    with pytest.raises(UnreadableFileError) as caught:
        open_regular_file(path, limit)
    return caught.value.reason


def test_a_regular_file_is_read(tmp_path: Path) -> None:
    path = tmp_path / "f"
    path.write_bytes(b"hello")
    assert open_regular_file(path, 100) == b"hello"


def test_a_file_exactly_at_the_cap_is_read(tmp_path: Path) -> None:
    path = tmp_path / "f"
    path.write_bytes(b"12345")
    assert open_regular_file(path, 5) == b"12345"


def test_a_file_over_the_cap_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "f"
    path.write_bytes(b"123456")
    assert _reason(path, 5) == "file is over 5 bytes"


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    assert _reason(tmp_path / "gone") == "file not found"


def test_a_directory_is_refused(tmp_path: Path) -> None:
    assert _reason(tmp_path) == "not a regular file"


def test_a_fifo_is_refused_without_blocking(tmp_path: Path) -> None:
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    assert _reason(fifo) == "not a regular file"


def test_a_symlink_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "t"
    target.write_bytes(b"x")
    link = tmp_path / "l"
    link.symlink_to(target)
    with pytest.raises(SymlinkError):
        open_regular_file(link, 100)


def test_a_symlink_swapped_in_after_the_check_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "t"
    target.write_bytes(b"x")
    link = tmp_path / "l"
    link.symlink_to(target)
    monkeypatch.setattr(workspace, "refuse_symlink", lambda _path: None)
    with pytest.raises(SymlinkError):
        open_regular_file(link, 100)


def test_the_unreadable_error_names_path_and_reason(tmp_path: Path) -> None:
    error = UnreadableFileError(tmp_path, "boom")
    assert str(error) == f"{tmp_path}: boom"


def _can_lock_now(path: Path) -> bool:
    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    finally:
        os.close(fd)
    return True


def test_append_line_adds_data_after_existing_lines(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    path.write_bytes(b"a\n")
    append_line(path, b"b\n", _Refused)
    assert path.read_bytes() == b"a\nb\n"


def test_append_line_creates_a_missing_file(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    append_line(path, b"x\n", _Refused)
    assert path.read_bytes() == b"x\n"


def test_append_line_refuses_a_file_without_a_final_newline(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    path.write_bytes(b"a")
    with pytest.raises(_Refused) as caught:
        append_line(path, b"b\n", _Refused)
    assert str(caught.value) == f"{path}: does not end in a newline, refusing to append"


def test_append_line_refuses_a_fifo_with_the_callers_error(tmp_path: Path) -> None:
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    with pytest.raises(_Refused) as caught:
        append_line(fifo, b"x\n", _Refused)
    assert str(caught.value) == f"{fifo}: not a regular file"


def test_append_line_refuses_a_symlink(tmp_path: Path) -> None:
    target = tmp_path / "target.jsonl"
    target.write_bytes(b"a\n")
    link = tmp_path / "link.jsonl"
    link.symlink_to(target)
    with pytest.raises(OSError, match="symbolic links"):
        append_line(link, b"b\n", _Refused)


def test_exclusive_lock_blocks_a_second_holder(tmp_path: Path) -> None:
    lock = tmp_path / ".lock"
    with exclusive_lock(lock):
        assert not _can_lock_now(lock)


def test_exclusive_lock_is_free_after_release(tmp_path: Path) -> None:
    lock = tmp_path / ".lock"
    with exclusive_lock(lock):
        pass
    assert _can_lock_now(lock)


def test_exclusive_lock_can_be_taken_again_after_release(tmp_path: Path) -> None:
    lock = tmp_path / ".lock"
    entered: list[int] = []
    with exclusive_lock(lock):
        entered.append(1)
    with exclusive_lock(lock):
        entered.append(2)
    assert entered == [1, 2]
