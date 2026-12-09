"""workspace.rules_digest: a stable fingerprint of the hand-written rule files."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_greenflag.workspace import LEARNED_RULES_FILE, RuleLoadError, rules_digest


def _folder(tmp_path: Path, **files: str) -> Path:
    for name, text in files.items():
        (tmp_path / f"{name}.dw").write_text(text)
    return tmp_path


def test_the_same_folder_gives_the_same_digest(tmp_path: Path) -> None:
    folder = _folder(tmp_path, a="version 1\n", b="version 1\n")
    assert rules_digest(folder) == rules_digest(folder)


def test_the_digest_is_sha256_hex(tmp_path: Path) -> None:
    assert len(rules_digest(_folder(tmp_path, a="x"))) == 64


def test_an_edited_file_changes_the_digest(tmp_path: Path) -> None:
    folder = _folder(tmp_path, a="one")
    before = rules_digest(folder)
    (folder / "a.dw").write_text("two")
    assert rules_digest(folder) != before


def test_a_comment_line_does_not_change_the_digest(tmp_path: Path) -> None:
    folder = _folder(tmp_path, a="forbid x on y\n")
    before = rules_digest(folder)
    (folder / "a.dw").write_text("# why\nforbid x on y\n")
    assert rules_digest(folder) == before


def test_blank_lines_do_not_change_the_digest(tmp_path: Path) -> None:
    folder = _folder(tmp_path, a="forbid x on y\n")
    before = rules_digest(folder)
    (folder / "a.dw").write_text("\n\nforbid x on y\n\n")
    assert rules_digest(folder) == before


def test_trailing_whitespace_does_not_change_the_digest(tmp_path: Path) -> None:
    folder = _folder(tmp_path, a="forbid x on y\n")
    before = rules_digest(folder)
    (folder / "a.dw").write_text("forbid x on y  \t\n")
    assert rules_digest(folder) == before


def test_a_real_rule_change_alters_the_digest_despite_comments(tmp_path: Path) -> None:
    folder = _folder(tmp_path, a="# c\nforbid x on y\n")
    before = rules_digest(folder)
    (folder / "a.dw").write_text("# c\nforbid x on z\n")
    assert rules_digest(folder) != before


def test_a_renamed_file_changes_the_digest(tmp_path: Path) -> None:
    folder = _folder(tmp_path, a="one")
    before = rules_digest(folder)
    (folder / "a.dw").rename(folder / "b.dw")
    assert rules_digest(folder) != before


def test_moving_text_between_files_changes_the_digest(tmp_path: Path) -> None:
    (tmp_path / "x").mkdir()
    (tmp_path / "y").mkdir()
    first = rules_digest(_folder(tmp_path / "x", a="ab", b="c"))
    assert first != rules_digest(_folder(tmp_path / "y", a="a", b="bc"))


def test_learned_rules_are_not_part_of_the_digest(tmp_path: Path) -> None:
    folder = _folder(tmp_path, a="one")
    before = rules_digest(folder)
    (folder / LEARNED_RULES_FILE).write_text("version 1\n")
    assert rules_digest(folder) == before


def test_a_folder_of_only_learned_rules_is_refused(tmp_path: Path) -> None:
    (tmp_path / LEARNED_RULES_FILE).write_text("version 1\n")
    with pytest.raises(RuleLoadError, match="no .dw files"):
        rules_digest(tmp_path)
