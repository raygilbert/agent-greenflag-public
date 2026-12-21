"""STORY-023: workspace.add_learned_rule writes rules/learned.dw safely. Hostile inputs refuse."""

from __future__ import annotations

import multiprocessing
import os
import stat
from pathlib import Path

import pytest

from agent_greenflag.workspace import (
    MAX_RULE_FILE_BYTES,
    AlreadyPresentError,
    LearnedRuleError,
    RuleLoadError,
    add_learned_rule,
    load_rule_files,
)

RULE = "forbid learned-count-aaaaaaaa on restart when count restart >= 3"
OTHER = "forbid learned-count-bbbbbbbb on scale when count scale >= 2"


WRITERS = 12


def _names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.name != ".learned.lock")


def _writer(folder: Path, number: int) -> None:
    text = f"forbid learned-count-{number:08x} on t{number} when count t{number} >= 3"
    add_learned_rule(folder, f"learned-count-{number:08x}", text)


@pytest.fixture
def raced(rules: Path) -> tuple[Path, list[int | None]]:
    context = multiprocessing.get_context("fork")
    procs = [context.Process(target=_writer, args=(rules, n)) for n in range(WRITERS)]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(timeout=60)
    return rules, [proc.exitcode for proc in procs]


@pytest.fixture
def rules(tmp_path: Path) -> Path:
    folder = tmp_path / "rules"
    folder.mkdir()
    (folder / "base.dw").write_text("version 1\nforbid base-one on drop when call.x == 1\n")
    return folder


def test_writes_version_header_first(rules: Path) -> None:
    add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    assert (rules / "learned.dw").read_text().splitlines()[0] == "version 1"


def test_comment_names_only_the_proposal_id(rules: Path) -> None:
    add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    assert (rules / "learned.dw").read_text().splitlines()[1] == "# learned: learned-count-aaaaaaaa"


def test_rule_line_follows_the_comment(rules: Path) -> None:
    add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    assert (rules / "learned.dw").read_text().splitlines()[2] == RULE


def test_returns_the_learned_path(rules: Path) -> None:
    assert add_learned_rule(rules, "learned-count-aaaaaaaa", RULE) == rules / "learned.dw"


def test_folder_loads_with_the_new_rule(rules: Path) -> None:
    add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    ids = [r.rule_id for _, rs in load_rule_files(rules) for r in rs]
    assert ids == ["base-one", "learned-count-aaaaaaaa"]


def test_second_rule_keeps_the_first(rules: Path) -> None:
    add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    add_learned_rule(rules, "learned-count-bbbbbbbb", OTHER)
    assert (rules / "learned.dw").read_text() == (
        f"version 1\n# learned: learned-count-aaaaaaaa\n{RULE}\n"
        f"# learned: learned-count-bbbbbbbb\n{OTHER}\n"
    )


def test_hand_written_content_is_preserved(rules: Path) -> None:
    (rules / "learned.dw").write_text("# mine\nforbid hand on x when call.y == 2")
    add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    assert (
        (rules / "learned.dw").read_text().startswith("# mine\nforbid hand on x when call.y == 2\n")
    )


def test_same_id_twice_is_already_present(rules: Path) -> None:
    add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    with pytest.raises(AlreadyPresentError):
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)


def test_already_present_error_subclasses_learned_rule_error() -> None:
    assert issubclass(AlreadyPresentError, LearnedRuleError)


def test_already_present_leaves_file_unchanged(rules: Path) -> None:
    add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    before = (rules / "learned.dw").read_bytes()
    with pytest.raises(AlreadyPresentError):
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    assert (rules / "learned.dw").read_bytes() == before


def test_single_file_rules_refused(tmp_path: Path) -> None:
    single = tmp_path / "rules.dw"
    single.write_text("forbid base-one on drop when call.x == 1\n")
    with pytest.raises(LearnedRuleError, match="folder"):
        add_learned_rule(single, "learned-count-aaaaaaaa", RULE)


def test_symlinked_rules_folder_refused(rules: Path, tmp_path: Path) -> None:
    link = tmp_path / "linked"
    link.symlink_to(rules, target_is_directory=True)
    with pytest.raises(LearnedRuleError, match="symlink"):
        add_learned_rule(link, "learned-count-aaaaaaaa", RULE)


def test_symlinked_rules_folder_writes_nothing(rules: Path, tmp_path: Path) -> None:
    link = tmp_path / "linked"
    link.symlink_to(rules, target_is_directory=True)
    with pytest.raises(LearnedRuleError):
        add_learned_rule(link, "learned-count-aaaaaaaa", RULE)
    assert not (rules / "learned.dw").exists()


def test_symlinked_learned_file_refused(rules: Path, tmp_path: Path) -> None:
    victim = tmp_path / "victim.dw"
    victim.write_text("version 1\n")
    (rules / "learned.dw").symlink_to(victim)
    with pytest.raises(LearnedRuleError, match="symlink"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)


def test_symlinked_learned_file_target_untouched(rules: Path, tmp_path: Path) -> None:
    victim = tmp_path / "victim.dw"
    victim.write_text("version 1\n")
    (rules / "learned.dw").symlink_to(victim)
    with pytest.raises(LearnedRuleError):
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    assert victim.read_text() == "version 1\n"


def test_dangling_learned_symlink_refused(rules: Path, tmp_path: Path) -> None:
    (rules / "learned.dw").symlink_to(tmp_path / "nowhere.dw")
    with pytest.raises(LearnedRuleError, match="symlink"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)


def test_fifo_learned_file_refused_without_hanging(rules: Path) -> None:
    os.mkfifo(rules / "learned.dw")
    with pytest.raises(LearnedRuleError, match="not a regular file"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)


def test_newline_injection_refused(rules: Path) -> None:
    with pytest.raises(LearnedRuleError, match="one plain line"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", f"{RULE}\n{OTHER}")


def test_newline_injection_writes_nothing(rules: Path) -> None:
    with pytest.raises(LearnedRuleError):
        add_learned_rule(rules, "learned-count-aaaaaaaa", f"{RULE}\n{OTHER}")
    assert not (rules / "learned.dw").exists()


def test_carriage_return_refused(rules: Path) -> None:
    with pytest.raises(LearnedRuleError, match="one plain line"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", f"{RULE}\rversion 1")


def test_version_header_as_rule_text_refused(rules: Path) -> None:
    with pytest.raises(LearnedRuleError, match="exactly one forbid rule"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", "version 1")


def test_comment_as_rule_text_refused(rules: Path) -> None:
    with pytest.raises(LearnedRuleError, match="exactly one forbid rule"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", "# forbid x")


def test_permit_rule_refused(rules: Path) -> None:
    with pytest.raises(LearnedRuleError, match="forbid rule"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE.replace("forbid", "permit", 1))


def test_syntax_error_refused(rules: Path) -> None:
    with pytest.raises(LearnedRuleError, match="does not parse"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", "forbid learned-count-aaaaaaaa nonsense")


def test_rule_id_mismatch_refused(rules: Path) -> None:
    with pytest.raises(LearnedRuleError, match="not 'learned-count-cccccccc'"):
        add_learned_rule(rules, "learned-count-cccccccc", RULE)


def test_duplicate_id_in_another_file_refused(rules: Path) -> None:
    (rules / "other.dw").write_text(f"{RULE}\n")
    with pytest.raises(LearnedRuleError, match="duplicate rule id"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)


def test_duplicate_id_in_another_file_is_not_already_present(rules: Path) -> None:
    (rules / "other.dw").write_text(f"{RULE}\n")
    with pytest.raises(LearnedRuleError) as caught:
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    assert not isinstance(caught.value, AlreadyPresentError)


def test_syntax_error_in_another_file_refused(rules: Path) -> None:
    (rules / "broken.dw").write_text("forbid oops\n")
    with pytest.raises(LearnedRuleError, match="cannot load rules"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)


def test_bad_existing_learned_file_refused(rules: Path) -> None:
    (rules / "learned.dw").write_text("forbid oops\n")
    with pytest.raises(LearnedRuleError, match="cannot load rules"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)


def test_bad_existing_learned_file_is_left_alone(rules: Path) -> None:
    (rules / "learned.dw").write_text("forbid oops\n")
    with pytest.raises(LearnedRuleError):
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    assert (rules / "learned.dw").read_text() == "forbid oops\n"


def test_non_utf8_learned_file_refused(rules: Path) -> None:
    (rules / "learned.dw").write_bytes(b"\xff\xfe")
    with pytest.raises(LearnedRuleError, match="invalid UTF-8"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)


def test_error_message_is_one_line(rules: Path) -> None:
    (rules / "broken.dw").write_text("forbid oops\n")
    with pytest.raises(LearnedRuleError) as caught:
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    assert len(str(caught.value).splitlines()) == 1


def test_error_does_not_echo_control_characters(rules: Path) -> None:
    with pytest.raises(LearnedRuleError) as caught:
        add_learned_rule(rules, "bad\x1b[31mid", RULE)
    assert "\x1b" not in str(caught.value)


def test_unwritable_folder_leaves_no_temp_file(rules: Path) -> None:
    rules.chmod(0o500)
    try:
        if os.access(rules, os.W_OK):
            pytest.skip("directory permissions are not enforced here")
        with pytest.raises(LearnedRuleError, match="cannot write"):
            add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    finally:
        rules.chmod(0o700)
    assert _names(rules) == ["base.dw"]


def test_failed_replace_cleans_up_temp(rules: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(src: object, dst: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("agent_greenflag.workspace.os.replace", refuse)
    with pytest.raises(LearnedRuleError, match="cannot write"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    assert _names(rules) == ["base.dw"]


def test_concurrent_writers_all_succeed(raced: tuple[Path, list[int | None]]) -> None:
    assert raced[1] == [0] * WRITERS


def test_concurrent_writers_all_rules_land(raced: tuple[Path, list[int | None]]) -> None:
    ids = {r.rule_id for _, rs in load_rule_files(raced[0]) for r in rs}
    assert ids == {f"learned-count-{n:08x}" for n in range(WRITERS)} | {"base-one"}


def test_rule_text_over_the_cap_refused(rules: Path) -> None:
    text = "forbid learned-count-aaaaaaaa on t when call.x == " + "a" * MAX_RULE_FILE_BYTES
    with pytest.raises(LearnedRuleError, match="over"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", text)


def _fill_to_cap(rules: Path, free: int) -> None:
    """Make learned.dw a comment file that leaves exactly `free` bytes under the cap."""
    body = b"#" * (MAX_RULE_FILE_BYTES - free - 1) + b"\n"
    (rules / "learned.dw").write_bytes(body)


def _addition_size() -> int:
    return len(f"# learned: learned-count-aaaaaaaa\n{RULE}\n")


def test_add_that_lands_exactly_on_the_cap_succeeds(rules: Path) -> None:
    _fill_to_cap(rules, _addition_size())
    add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    assert (rules / "learned.dw").stat().st_size == MAX_RULE_FILE_BYTES


def test_add_after_reaching_the_cap_is_refused_not_unreadable(rules: Path) -> None:
    _fill_to_cap(rules, _addition_size())
    add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    with pytest.raises(LearnedRuleError, match="would be over"):
        add_learned_rule(rules, "learned-count-bbbbbbbb", OTHER)


def test_add_one_byte_past_the_cap_refused(rules: Path) -> None:
    _fill_to_cap(rules, _addition_size() - 1)
    with pytest.raises(LearnedRuleError, match="would be over"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)


def test_symlinked_sibling_refused_like_load_rule_files(rules: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.dw"
    outside.write_text("forbid out-one on z when call.x == 1\n")
    (rules / "sibling.dw").symlink_to(outside)
    with pytest.raises(LearnedRuleError, match="symlink"):
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)


def test_load_rule_files_refuses_a_symlinked_file(rules: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.dw"
    outside.write_text("forbid out-one on z when call.x == 1\n")
    (rules / "sibling.dw").symlink_to(outside)
    with pytest.raises(RuleLoadError, match="symlink"):
        load_rule_files(rules)


def test_existing_file_mode_is_kept(rules: Path) -> None:
    (rules / "learned.dw").write_text("version 1\n")
    (rules / "learned.dw").chmod(0o640)
    add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    assert stat.S_IMODE((rules / "learned.dw").stat().st_mode) == 0o640


def test_new_file_mode_follows_the_umask(rules: Path) -> None:
    old = os.umask(0o027)
    try:
        add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    finally:
        os.umask(old)
    assert stat.S_IMODE((rules / "learned.dw").stat().st_mode) == 0o640


def test_whitespace_only_existing_file_gets_the_header(rules: Path) -> None:
    (rules / "learned.dw").write_text("\n  \n")
    add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    assert (rules / "learned.dw").read_text().splitlines()[0] == "version 1"


def test_empty_existing_file_gets_the_header(rules: Path) -> None:
    (rules / "learned.dw").write_text("")
    add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    assert (rules / "learned.dw").read_text().startswith("version 1\n")


def test_headerless_hand_written_file_stays_headerless(rules: Path) -> None:
    (rules / "learned.dw").write_text("forbid hand on x when call.y == 2\n")
    add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    assert (rules / "learned.dw").read_text().startswith("forbid hand")


def test_crlf_file_gets_crlf_lines(rules: Path) -> None:
    (rules / "learned.dw").write_bytes(b"version 1\r\n")
    add_learned_rule(rules, "learned-count-aaaaaaaa", RULE)
    assert (rules / "learned.dw").read_bytes() == (
        f"version 1\r\n# learned: learned-count-aaaaaaaa\r\n{RULE}\r\n".encode()
    )
