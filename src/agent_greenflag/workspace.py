"""Where a project keeps its rules and traces, and how a rules folder loads into an engine.

Shared by the gate adapters (through agent_greenflag.gate.session) and by agent_greenflag.replay.
This
module imports no gate or cli code, so core-adjacent modules may use it
(tests/test_architecture.py).
Failures raise RuleLoadError, a plain exception: each caller decides how to report it.
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import TypeVar

from agent_greenflag.engine.builtin import BuiltinEngine, clean_text, is_unsafe_char
from agent_greenflag.rules import Effect, Rule, parse_rules, rule_id_key

DEFAULT_RULES = Path("rules")
DEFAULT_TRACES = Path("traces")
INTERVENTIONS_FILE = "interventions.jsonl"
RULE_FILE_SUFFIX = ".dw"
LEARNED_RULES_FILE = "learned.dw"
LOCK_FILE = ".learned.lock"
MAX_RULE_FILE_BYTES = 1_000_000
SESSION_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")

E = TypeVar("E", bound=Exception)


class RuleLoadError(Exception):
    """The rules cannot be loaded. The message starts with 'cannot load rules:'."""


class SymlinkError(Exception):
    """A path is a symbolic link, which is refused. path is the link as given."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"refusing symlink {path}")
        self.path = path


def refuse_symlink(path: Path) -> None:
    """Raise SymlinkError when path is a symbolic link. A dangling link is refused too."""
    if path.is_symlink():
        raise SymlinkError(path)


class UnreadableFileError(Exception):
    """A file cannot be read as a bounded regular file. `reason` is a short phrase, no path."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


def open_regular_file(path: Path, max_bytes: int) -> bytes:
    """Read a regular file of at most max_bytes, without following a symlink or blocking.

    Opens with O_NOFOLLOW | O_NONBLOCK, then checks the opened descriptor is a regular file, so a
    link swapped in after a check, a FIFO or a device cannot hang or redirect the read.
    Raises SymlinkError for a link, UnreadableFileError for anything else.
    """
    refuse_symlink(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError as err:
        raise UnreadableFileError(path, "file not found") from err
    except OSError as err:
        if err.errno == errno.ELOOP:
            raise SymlinkError(path) from err
        raise UnreadableFileError(path, f"cannot read file: {err.strerror or 'os error'}") from err
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise UnreadableFileError(path, "not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            data = handle.read(max_bytes + 1)
    except OSError as err:
        reason = f"cannot read file: {err.strerror or 'os error'}"
        raise UnreadableFileError(path, reason) from err
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        raise UnreadableFileError(path, f"file is over {max_bytes} bytes")
    return data


def append_line(path: Path, data: bytes, error: type[E]) -> None:
    """Append data to an existing or new regular file, raising error on a file that is not one.

    Opens with O_APPEND | O_NOFOLLOW | O_NONBLOCK, so a symlink or a FIFO cannot redirect or hang
    the open, then checks the opened descriptor is a regular file that is empty or ends in a
    newline. Raises error("<path>: not a regular file") or error("<path>: does not end in a
    newline, refusing to append"). An OSError from the open (a symlink gives ELOOP) is not caught:
    the caller wraps it in its own error.
    """
    shown = clean_text(str(path))
    flags = os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(path, flags, 0o600)
    try:
        status = os.fstat(fd)
        if not stat.S_ISREG(status.st_mode):
            raise error(f"{shown}: not a regular file")
        if status.st_size and os.pread(fd, 1, status.st_size - 1) != b"\n":
            raise error(f"{shown}: does not end in a newline, refusing to append")
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view) :]
    finally:
        os.close(fd)


@contextmanager
def exclusive_lock(lock_path: Path) -> Iterator[None]:
    """Hold an exclusive flock on lock_path, created with mode 0o600 when missing.

    O_NOFOLLOW refuses a symlink at lock_path. An OSError from the open propagates unchanged for
    the caller to report. The lock file stays on disk after release.
    """
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def parse_json_object(raw: bytes, where: str, error: type[E]) -> dict[str, object]:
    """Parse one untrusted JSON line into an object, raising error("where: reason") on any fault.

    Handles bad UTF-8, bad JSON, numbers past the integer digit limit, nesting that is too
    deep, a non-object top level, and duplicate keys.
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as err:
        raise error(f"{where}: invalid UTF-8") from err
    try:
        parsed: object = json.loads(text, object_pairs_hook=_object_without_duplicates)
    except RecursionError as err:
        raise error(f"{where}: nested too deeply") from err
    except _DuplicateKeyError as err:
        raise error(f"{where}: duplicate key") from err
    except ValueError as err:
        # json.JSONDecodeError, or a number past the integer digit limit.
        raise error(f"{where}: invalid JSON") from err
    if not isinstance(parsed, dict):
        raise error(f"{where}: expected a JSON object")
    return parsed


class _DuplicateKeyError(ValueError):
    pass


def _object_without_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise _DuplicateKeyError
    return dict(pairs)


def load_rule_files(rules: Path) -> list[tuple[Path, tuple[Rule, ...]]]:
    """Load a .dw file, or a folder of them, as (file, its rules). Empty or duplicate rules fail."""
    try:
        by_file = [
            (path, parse_rules(read_rule_text(path), source=str(path)))
            for path in rule_files(rules)
        ]
    except (OSError, ValueError) as err:
        raise RuleLoadError(f"cannot load rules: {err}") from err
    if not any(file_rules for _, file_rules in by_file):
        raise RuleLoadError("cannot load rules: no rules defined")
    _require_unique_ids(by_file)
    return by_file


def read_rule_text(path: Path) -> str:
    """Read one rule file: not a symlink, a regular file, within MAX_RULE_FILE_BYTES, UTF-8."""
    try:
        return open_regular_file(path, MAX_RULE_FILE_BYTES).decode("utf-8")
    except (SymlinkError, UnreadableFileError) as err:
        raise ValueError(str(err)) from err
    except UnicodeDecodeError as err:
        raise ValueError(f"{path}: invalid UTF-8") from err


def _require_unique_ids(by_file: list[tuple[Path, tuple[Rule, ...]]]) -> None:
    seen: set[str] = set()
    for _, file_rules in by_file:
        for rule in file_rules:
            if rule_id_key(rule.rule_id) in seen:
                raise RuleLoadError(
                    f"cannot load rules: duplicate rule id {rule.rule_id!r} across files"
                )
            seen.add(rule_id_key(rule.rule_id))


def rules_digest(rules: Path) -> str:
    """SHA-256 of the hand-written rule files: sorted file names with their rule text.

    Comment lines (first non-blank character `#`), blank lines and trailing whitespace are left
    out, so an edit that cannot change what a rule does does not make proposals look stale.

    learned.dw is left out on purpose. Approving a proposal appends to it, which must not make
    the other proposals from the same learn run look stale; the re-verify step covers it.
    Raises RuleLoadError when a file cannot be read or the folder holds no other .dw file.
    """
    files = [path for path in rule_files(rules) if path.name != LEARNED_RULES_FILE]
    if not files:
        raise RuleLoadError(f"cannot load rules: no {RULE_FILE_SUFFIX} files in {rules}")
    digest = hashlib.sha256()
    try:
        for path in files:
            name = path.name.encode()
            text = _rule_text_only(read_rule_text(path)).encode()
            digest.update(len(name).to_bytes(8, "big") + name)
            digest.update(len(text).to_bytes(8, "big") + text)
    except ValueError as err:
        raise RuleLoadError(f"cannot load rules: {err}") from err
    return digest.hexdigest()


def _rule_text_only(text: str) -> str:
    lines = (line.rstrip() for line in text.splitlines())
    return "\n".join(line for line in lines if line and not line.lstrip().startswith("#"))


def load_rule_set(rules: Path, *more: Path) -> tuple[Rule, ...]:
    """Every rule from a .dw file, or from a folder of them, and from each of `more`.

    Every path must hold at least one rule. A rule id may appear only once across all of them.
    """
    by_file = [entry for path in (rules, *more) for entry in load_rule_files(path)]
    _require_unique_ids(by_file)
    return tuple(rule for _, file_rules in by_file for rule in file_rules)


def load_builtin_engine(rules: Path, *more: Path) -> BuiltinEngine:
    """The built-in engine over load_rule_set(rules, *more)."""
    return BuiltinEngine(load_rule_set(rules, *more))


def rule_files(rules: Path) -> list[Path]:
    """The .dw files of a rules path, sorted: the file itself, or a folder's *.dw files.

    Raises RuleLoadError when a folder holds none.
    """
    if not rules.is_dir():
        return [rules]
    files = sorted(rules.glob(f"*{RULE_FILE_SUFFIX}"))
    if not files:
        raise RuleLoadError(f"cannot load rules: no {RULE_FILE_SUFFIX} files in {rules}")
    return files


class LearnedRuleError(ValueError):
    """A learned rule cannot be added. The message is one line and holds only cleaned text."""


class AlreadyPresentError(LearnedRuleError):
    """The rule id is already in rules/learned.dw. Nothing was written."""


class RuleConflictError(LearnedRuleError):
    """learned.dw already holds this id, but for a different rule. Nothing was written."""


def add_learned_rule(rules_dir: Path, rule_id: str, rule_text: str) -> Path:
    """Append one forbid rule to rules_dir/learned.dw and return that path.

    rules_dir must be a real folder. rule_text must be one forbid rule line whose id is rule_id.
    The whole folder is parsed with the new rule before anything is written, so a duplicate id,
    a syntax error or an unreadable file anywhere refuses. The result may not pass
    MAX_RULE_FILE_BYTES, the same cap reading uses. The file is replaced atomically, under an
    exclusive lock on rules_dir/.learned.lock so concurrent adds all land. An existing file keeps
    its mode and line endings. A new one gets `version 1` first. An existing file that is empty
    or only whitespace also gets that header. A hand-written file with no header is kept as it
    is, because a file with no declaration is version 1. Adding an id that learned.dw already
    holds raises AlreadyPresentError. Any other fault raises LearnedRuleError.

    Only the last part of rules_dir and of learned.dw is checked for symlinks. A link in a parent
    folder is followed.
    """
    try:
        refuse_symlink(rules_dir)
        target = rules_dir / LEARNED_RULES_FILE
        refuse_symlink(target)
    except SymlinkError as err:
        raise LearnedRuleError(f"refusing symlink {clean_text(str(err.path))}") from err
    if not rules_dir.is_dir():
        raise LearnedRuleError(f"rules must be a folder: {clean_text(str(rules_dir))}")
    _check_rule_line(rule_id, rule_text)
    with _locked(rules_dir):
        _add_locked(rules_dir, target, rule_id, rule_text)
    return target


def _add_locked(rules_dir: Path, target: Path, rule_id: str, rule_text: str) -> None:
    try:
        existing = read_rule_text(target) if target.exists() else None
        held = [] if existing is None else [r.rule_id for r in parse_rules(existing, str(target))]
    except (OSError, ValueError) as err:
        raise LearnedRuleError(_cannot_load(err)) from err
    if rule_id_key(rule_id) in {rule_id_key(found) for found in held}:
        stored = next(
            r
            for r in parse_rules(existing or "", str(target))
            if rule_id_key(r.rule_id) == rule_id_key(rule_id)
        )
        if _same_rule(stored, rule_text):
            raise AlreadyPresentError(f"rule {clean_text(rule_id)!r} is already in {target.name}")
        raise RuleConflictError(
            f"rule id {clean_text(rule_id)!r} is already used in {target.name} by a different rule"
        )
    content = _learned_content(existing, rule_id, rule_text)
    if len(content.encode("utf-8")) > MAX_RULE_FILE_BYTES:
        raise LearnedRuleError(f"{target.name} would be over {MAX_RULE_FILE_BYTES} bytes")
    try:
        by_file = [(target, parse_rules(content, str(target)))]
        for path in rule_files(rules_dir):
            if path != target:
                by_file.append((path, parse_rules(read_rule_text(path), str(path))))
        _require_unique_ids(by_file)
    except RuleLoadError as err:
        raise LearnedRuleError(clean_text(str(err))) from err
    except (OSError, ValueError) as err:
        raise LearnedRuleError(_cannot_load(err)) from err
    _replace_atomically(target, content)


def _same_rule(stored: Rule, rule_text: str) -> bool:
    (wanted,) = parse_rules(rule_text)
    return replace(stored, line=0) == replace(wanted, line=0)


def _cannot_load(err: Exception) -> str:
    return clean_text(f"cannot load rules: {err}")


@contextmanager
def _locked(rules_dir: Path) -> Iterator[None]:
    """Hold an exclusive flock on a lock file in rules_dir. The file stays; it is not a .dw file."""
    try:
        fd = os.open(rules_dir / LOCK_FILE, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as err:
        raise LearnedRuleError(_cannot_write(err, "cannot lock rules folder")) from err
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _cannot_write(err: OSError, what: str = "") -> str:
    detail = f"{what}: " if what else ""
    return f"cannot write {LEARNED_RULES_FILE}: {detail}{err.strerror or 'os error'}"


def _check_rule_line(rule_id: str, rule_text: str) -> None:
    if len(rule_text.encode("utf-8", errors="replace")) > MAX_RULE_FILE_BYTES:
        raise LearnedRuleError(f"rule text is over {MAX_RULE_FILE_BYTES} bytes")
    if not rule_text or rule_text != rule_text.strip():
        raise LearnedRuleError("rule text must be one plain line")
    if any(is_unsafe_char(char) for char in rule_text):
        raise LearnedRuleError("rule text must be one plain line")
    try:
        rules = parse_rules(rule_text)
    except ValueError as err:
        raise LearnedRuleError(f"rule text does not parse: {clean_text(str(err))}") from err
    if len(rules) != 1:
        raise LearnedRuleError("rule text must be exactly one forbid rule")
    if rules[0].effect is not Effect.FORBID:
        raise LearnedRuleError("rule text must be a forbid rule")
    if rules[0].rule_id != rule_id:
        raise LearnedRuleError(
            f"rule text names {clean_text(rules[0].rule_id)!r}, not {clean_text(rule_id)!r}"
        )


def _learned_content(existing: str | None, rule_id: str, rule_text: str) -> str:
    eol = "\r\n" if existing is not None and "\r\n" in existing else "\n"
    head = f"version 1{eol}" if existing is None or not existing.strip() else existing
    if not head.endswith("\n"):
        head += eol
    return f"{head}# learned: {rule_id}{eol}{rule_text}{eol}"


def _replace_atomically(target: Path, content: str) -> None:
    temp_name: str | None = None
    try:
        mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else _new_file_mode()
        fd, temp_name = tempfile.mkstemp(dir=target.parent, prefix=".learned-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        os.replace(temp_name, target)
        _fsync_folder(target.parent)
    except OSError as err:
        if temp_name is not None:
            Path(temp_name).unlink(missing_ok=True)
        raise LearnedRuleError(_cannot_write(err)) from err


def _new_file_mode() -> int:
    """0o666 without the process umask, the mode open() would give a new file."""
    umask = os.umask(0)
    os.umask(umask)
    return 0o666 & ~umask


def _fsync_folder(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
