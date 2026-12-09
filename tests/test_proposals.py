"""STORY-020/023: proposals and decisions round-trip, rewrite byte-identically, fail closed."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import replace
from pathlib import Path

import pytest

from agent_greenflag.learn import mine, proposals
from agent_greenflag.learn.proposals import (
    Blocked,
    Decision,
    Evidence,
    Pattern,
    Proposal,
    ProposalsError,
    Prover,
    Replay,
    append_decision,
    decision_state,
    new_decision,
    open_proposals,
    proposal_digest,
    read_decisions,
    read_proposals,
    renamed_rule,
    write_proposal,
)

ID = "learned-precedes-0123abcd"
RULE = (
    f"forbid {ID} on rollback when unseen health_check where arg.service == call.service "
    'say "health_check first"'
)


def _proposal(id: str = ID, rule: str = RULE, sentence: str | None = None) -> Proposal:
    return Proposal(
        id=id,
        rule=rule,
        sentence=sentence,
        pattern=Pattern("precedes", "rollback", "health_check", "service"),
        evidence=Evidence(12, 12, 0, ("s1", "s2")),
        replay=Replay(20, 2, 0, (Blocked("inc1", 4, "traces/inc1.jsonl:4"),)),
        prover=Prover(6, True, True, (("P1", "proved"), ("P2", "timeout"))),
        rules_sha256="a" * 64,
    )


def _path(root: Path) -> Path:
    return root / "proposals" / f"{ID}.json"


def _edit(root: Path, **changes: object) -> None:
    record = json.loads(_path(root).read_text())
    record.update(changes)
    _path(root).write_text(json.dumps(record))


def _decide(who: str = "ana", when: str = "2026-12-03T10:00:00Z") -> Decision:
    return new_decision(_proposal(), "approved", who, clock=lambda: when)


def test_a_proposal_reads_back_as_written(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    assert read_proposals(tmp_path) == [_proposal()]


def test_a_sentence_reads_back(tmp_path: Path) -> None:
    sentence = proposals.plain_sentence(_proposal().pattern)
    write_proposal(tmp_path, _proposal(sentence=sentence))
    assert read_proposals(tmp_path)[0].sentence == sentence


def test_a_rewrite_is_byte_identical(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    first = _path(tmp_path).read_bytes()
    write_proposal(tmp_path, _proposal())
    assert _path(tmp_path).read_bytes() == first


def test_the_file_has_sorted_keys_and_a_trailing_newline(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    text = _path(tmp_path).read_text()
    assert text == json.dumps(json.loads(text), sort_keys=True, indent=2) + "\n"


def test_the_file_has_no_timestamp(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    assert "when" not in json.loads(_path(tmp_path).read_text())


def test_a_missing_folder_reads_as_empty(tmp_path: Path) -> None:
    assert read_proposals(tmp_path) == []


def test_proposals_are_sorted_by_id(tmp_path: Path) -> None:
    other = "learned-precedes-00000001"
    write_proposal(tmp_path, _proposal())
    write_proposal(tmp_path, _proposal(id=other, rule=RULE.replace(ID, other)))
    assert [p.id for p in read_proposals(tmp_path)] == [other, ID]


def test_a_failed_write_leaves_the_old_file_and_no_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_proposal(tmp_path, _proposal())
    before = _path(tmp_path).read_bytes()

    def boom(src: object, dst: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(ProposalsError):
        write_proposal(tmp_path, _proposal(sentence="changed"))
    assert (_path(tmp_path).read_bytes(), sorted(os.listdir(_path(tmp_path).parent))) == (
        before,
        [f"{ID}.json"],
    )


def test_a_symlinked_target_is_refused_on_write(tmp_path: Path) -> None:
    (tmp_path / "proposals").mkdir()
    (tmp_path / "elsewhere").write_text("x")
    _path(tmp_path).symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ProposalsError, match="symlink"):
        write_proposal(tmp_path, _proposal())


def test_a_symlinked_folder_is_refused_on_write(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "proposals").symlink_to(tmp_path / "real")
    with pytest.raises(ProposalsError, match="symlink"):
        write_proposal(tmp_path, _proposal())


def test_a_symlinked_proposal_is_refused_on_read(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    moved = tmp_path / "moved.json"
    _path(tmp_path).rename(moved)
    _path(tmp_path).symlink_to(moved)
    with pytest.raises(ProposalsError, match="symlink"):
        read_proposals(tmp_path)


def test_a_huge_file_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    _path(tmp_path).write_text(" " * (proposals.MAX_FILE_BYTES + 1))
    with pytest.raises(ProposalsError, match="over"):
        read_proposals(tmp_path)


def test_deep_nesting_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    _path(tmp_path).write_text("[" * 100_000)
    with pytest.raises(ProposalsError, match="nested too deeply"):
        read_proposals(tmp_path)


def test_duplicate_keys_are_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    _path(tmp_path).write_text('{"schema_version": 1, "schema_version": 1}')
    with pytest.raises(ProposalsError, match="duplicate key"):
        read_proposals(tmp_path)


def test_a_wrong_schema_version_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    _edit(tmp_path, schema_version=2)
    with pytest.raises(ProposalsError, match="schema_version must be 1"):
        read_proposals(tmp_path)


def test_a_boolean_schema_version_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    _edit(tmp_path, schema_version=True)
    with pytest.raises(ProposalsError, match="schema_version must be 1"):
        read_proposals(tmp_path)


def test_an_id_that_differs_from_the_file_name_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    _path(tmp_path).rename(tmp_path / "proposals" / "learned-precedes-ffffffff.json")
    with pytest.raises(ProposalsError, match="does not match the file name"):
        read_proposals(tmp_path)


def test_a_rule_with_another_id_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    _edit(tmp_path, rule=RULE.replace(ID, "learned-precedes-ffffffff"))
    with pytest.raises(ProposalsError, match="whose id is the proposal id"):
        read_proposals(tmp_path)


def test_a_two_line_rule_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    _edit(tmp_path, rule=RULE + "\n" + RULE.replace(ID, "learned-precedes-ffffffff"))
    with pytest.raises(ProposalsError, match="control or bidi"):
        read_proposals(tmp_path)


def test_a_rule_that_does_not_parse_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    _edit(tmp_path, rule="nonsense")
    with pytest.raises(ProposalsError, match="does not parse"):
        read_proposals(tmp_path)


def test_a_wrong_field_type_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    _edit(tmp_path, evidence="lots")
    with pytest.raises(ProposalsError, match="field 'evidence' must be dict"):
        read_proposals(tmp_path)


def test_a_bad_property_verdict_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    record = json.loads(_path(tmp_path).read_text())
    record["prover"]["properties"] = {"P1": "maybe"}
    _path(tmp_path).write_text(json.dumps(record))
    with pytest.raises(ProposalsError, match="must be one of proved"):
        read_proposals(tmp_path)


def test_an_unwritable_proposal_is_refused_before_any_file_exists(tmp_path: Path) -> None:
    with pytest.raises(ProposalsError):
        write_proposal(tmp_path, _proposal(id="../evil"))
    assert not (tmp_path / "proposals").exists()


def test_a_decision_reads_back_as_appended(tmp_path: Path) -> None:
    append_decision(tmp_path, _decide())
    assert read_decisions(tmp_path) == [_decide()]


def test_the_decision_line_has_the_documented_keys(tmp_path: Path) -> None:
    append_decision(tmp_path, _decide())
    line = (tmp_path / "proposals" / "decisions.jsonl").read_text()
    assert sorted(json.loads(line)) == [
        "decision",
        "id",
        "name",
        "note",
        "proposal_sha256",
        "rule",
        "schema_version",
        "verification",
        "when",
        "who",
    ]


def test_the_decision_pins_the_proposal_digest(tmp_path: Path) -> None:
    assert _decide().proposal_sha256 == proposal_digest(_proposal())


def test_the_decision_clock_is_injected(tmp_path: Path) -> None:
    assert _decide(when="2030-01-02T03:04:05Z").when == "2030-01-02T03:04:05Z"


def test_appending_keeps_earlier_lines_untouched(tmp_path: Path) -> None:
    append_decision(tmp_path, _decide())
    first = (tmp_path / "proposals" / "decisions.jsonl").read_bytes()
    append_decision(tmp_path, _decide(who="bo"))
    assert (tmp_path / "proposals" / "decisions.jsonl").read_bytes().startswith(first)


def test_a_second_append_adds_exactly_one_line(tmp_path: Path) -> None:
    append_decision(tmp_path, _decide())
    append_decision(tmp_path, _decide(who="bo"))
    assert len(read_decisions(tmp_path)) == 2


def test_a_control_character_in_who_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ProposalsError, match="control or bidi"):
        append_decision(tmp_path, _decide(who="a\x1bb"))


def test_a_bidi_character_in_who_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ProposalsError, match="control or bidi"):
        append_decision(tmp_path, _decide(who="a‮b"))


def test_a_long_who_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ProposalsError, match="over 100"):
        append_decision(tmp_path, _decide(who="a" * 101))


def test_a_refused_decision_leaves_no_file(tmp_path: Path) -> None:
    with pytest.raises(ProposalsError):
        append_decision(tmp_path, _decide(who=""))
    assert not (tmp_path / "proposals" / "decisions.jsonl").exists()


def test_a_non_utc_time_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ProposalsError, match="UTC"):
        append_decision(tmp_path, _decide(when="2026-12-03 10:00"))


def test_a_symlinked_decisions_file_is_refused_on_append(tmp_path: Path) -> None:
    (tmp_path / "proposals").mkdir()
    (tmp_path / "elsewhere").write_text("")
    (tmp_path / "proposals" / "decisions.jsonl").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ProposalsError, match="symlink"):
        append_decision(tmp_path, _decide())


def test_a_bad_decision_line_names_file_and_line(tmp_path: Path) -> None:
    append_decision(tmp_path, _decide())
    with (tmp_path / "proposals" / "decisions.jsonl").open("a") as handle:
        handle.write("not json\n")
    with pytest.raises(ProposalsError, match=r"decisions\.jsonl:2: invalid JSON"):
        read_decisions(tmp_path)


def test_a_duplicate_key_in_a_decision_is_refused(tmp_path: Path) -> None:
    (tmp_path / "proposals").mkdir()
    (tmp_path / "proposals" / "decisions.jsonl").write_text('{"who": "a", "who": "b"}\n')
    with pytest.raises(ProposalsError, match=r"decisions\.jsonl:1: duplicate key"):
        read_decisions(tmp_path)


def test_a_boolean_schema_version_in_a_decision_is_refused(tmp_path: Path) -> None:
    append_decision(tmp_path, _decide())
    path = tmp_path / "proposals" / "decisions.jsonl"
    path.write_text(path.read_text().replace('"schema_version": 1', '"schema_version": true'))
    with pytest.raises(ProposalsError, match=r"decisions\.jsonl:1: schema_version must be 1"):
        read_decisions(tmp_path)


def test_a_decided_proposal_leaves_the_open_list(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    append_decision(tmp_path, _decide())
    assert open_proposals(tmp_path) == []


def test_an_undecided_proposal_stays_open(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    assert [p.id for p in open_proposals(tmp_path)] == [ID]


def test_the_first_decision_for_an_id_stands(tmp_path: Path) -> None:
    append_decision(tmp_path, replace(_decide(), decision="rejected"))
    append_decision(tmp_path, _decide())
    assert decision_state(read_decisions(tmp_path), ID) == "rejected"


def test_an_unknown_id_has_no_decision_state(tmp_path: Path) -> None:
    assert decision_state(read_decisions(tmp_path), ID) is None


def _fifo(path: Path) -> None:
    path.parent.mkdir(exist_ok=True)
    os.mkfifo(path)


def test_a_fifo_decisions_file_is_refused_on_append(tmp_path: Path) -> None:
    _fifo(tmp_path / "proposals" / "decisions.jsonl")
    with pytest.raises(ProposalsError, match="not a regular file"):
        append_decision(tmp_path, _decide())


def test_a_fifo_decisions_file_is_refused_on_read(tmp_path: Path) -> None:
    _fifo(tmp_path / "proposals" / "decisions.jsonl")
    with pytest.raises(ProposalsError, match="not a regular file"):
        read_decisions(tmp_path)


def test_a_fifo_proposal_is_refused_on_read(tmp_path: Path) -> None:
    _fifo(_path(tmp_path))
    with pytest.raises(ProposalsError, match="not a regular file"):
        read_proposals(tmp_path)


def test_a_symlinked_decisions_file_is_refused_on_read(tmp_path: Path) -> None:
    (tmp_path / "proposals").mkdir()
    (tmp_path / "elsewhere").write_text("")
    (tmp_path / "proposals" / "decisions.jsonl").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ProposalsError, match="symlink"):
        read_decisions(tmp_path)


def test_a_right_to_left_mark_in_who_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ProposalsError, match="control or bidi"):
        append_decision(tmp_path, _decide(who="a\u200fb"))


def test_a_zero_width_space_in_who_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ProposalsError, match="control or bidi"):
        append_decision(tmp_path, _decide(who="a\u200bb"))


def test_a_line_separator_in_a_sentence_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    _edit(tmp_path, sentence="a\u2028b")
    with pytest.raises(ProposalsError, match="control or bidi"):
        read_proposals(tmp_path)


def test_a_tag_character_in_a_note_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ProposalsError, match="control or bidi"):
        append_decision(tmp_path, replace(_decide(), note="a\U000e0041b"))


def test_a_read_only_folder_fails_as_a_proposals_error(tmp_path: Path) -> None:
    (tmp_path / "proposals").mkdir()
    (tmp_path / "proposals").chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        if os.access(tmp_path / "proposals", os.W_OK):
            pytest.skip("directory permissions are not enforced here")
        with pytest.raises(ProposalsError, match="cannot write|Permission"):
            write_proposal(tmp_path, _proposal())
    finally:
        (tmp_path / "proposals").chmod(stat.S_IRWXU)


def test_a_pattern_kind_that_disagrees_with_the_id_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    record = json.loads(_path(tmp_path).read_text())
    record["pattern"]["kind"] = "count"
    _path(tmp_path).write_text(json.dumps(record))
    with pytest.raises(ProposalsError, match="does not match the proposal id"):
        read_proposals(tmp_path)


def test_a_pattern_tool_that_is_not_the_rules_tool_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    record = json.loads(_path(tmp_path).read_text())
    record["pattern"]["tool"] = "restart"
    _path(tmp_path).write_text(json.dumps(record))
    with pytest.raises(ProposalsError, match="not the tool the rule guards"):
        read_proposals(tmp_path)


def test_a_pattern_name_with_a_space_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    record = json.loads(_path(tmp_path).read_text())
    record["pattern"]["join"] = "a b"
    _path(tmp_path).write_text(json.dumps(record))
    with pytest.raises(ProposalsError, match="not a plain name"):
        read_proposals(tmp_path)


def test_the_name_pattern_is_the_miners() -> None:
    assert proposals._NAME.pattern == mine._NAME.pattern


def test_an_unknown_top_level_key_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    _edit(tmp_path, extra=1)
    with pytest.raises(ProposalsError, match="unknown field 'extra'"):
        read_proposals(tmp_path)


def test_an_unknown_nested_key_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    record = json.loads(_path(tmp_path).read_text())
    record["replay"]["extra"] = 1
    _path(tmp_path).write_text(json.dumps(record))
    with pytest.raises(ProposalsError, match="unknown field 'extra'"):
        read_proposals(tmp_path)


def test_an_unknown_key_in_a_decision_is_refused(tmp_path: Path) -> None:
    append_decision(tmp_path, _decide())
    path = tmp_path / "proposals" / "decisions.jsonl"
    path.write_text(path.read_text().replace('"who"', '"extra": 1, "who"'))
    with pytest.raises(ProposalsError, match=r"decisions\.jsonl:1: unknown field"):
        read_decisions(tmp_path)


def test_an_oversized_number_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    record = json.loads(_path(tmp_path).read_text())
    record["replay"]["sessions"] = 2**40
    _path(tmp_path).write_text(json.dumps(record))
    with pytest.raises(ProposalsError, match="field 'sessions' must be an integer"):
        read_proposals(tmp_path)


def test_a_float_count_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    record = json.loads(_path(tmp_path).read_text())
    record["replay"]["sessions"] = 2.0
    _path(tmp_path).write_text(json.dumps(record))
    with pytest.raises(ProposalsError, match="field 'sessions' must be an integer"):
        read_proposals(tmp_path)


def test_appending_after_a_line_without_a_newline_is_refused(tmp_path: Path) -> None:
    append_decision(tmp_path, _decide())
    path = tmp_path / "proposals" / "decisions.jsonl"
    path.write_bytes(path.read_bytes().rstrip(b"\n"))
    with pytest.raises(ProposalsError, match="does not end in a newline"):
        append_decision(tmp_path, _decide(who="bo"))


def test_a_decision_error_path_is_cleaned(tmp_path: Path) -> None:
    folder = tmp_path / "bad\u202ename"
    folder.mkdir()
    (folder / "proposals").mkdir()
    (folder / "proposals" / "decisions.jsonl").write_text("[]\n")
    with pytest.raises(ProposalsError) as raised:
        read_decisions(folder)
    assert "\u202e" not in str(raised.value)


def test_the_blocked_limit_is_documented() -> None:
    assert "at most MAX_LIST" in (proposals.Replay.__doc__ or "")


def test_a_proposal_without_a_rules_digest_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    record = json.loads(_path(tmp_path).read_text())
    del record["rules_sha256"]
    _path(tmp_path).write_text(json.dumps(record))
    with pytest.raises(ProposalsError, match="rules_sha256"):
        read_proposals(tmp_path)


def test_a_malformed_rules_digest_is_refused(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal())
    _edit(tmp_path, rules_sha256="nope")
    with pytest.raises(ProposalsError, match="not a SHA-256 digest"):
        read_proposals(tmp_path)


def test_renaming_a_malformed_rule_raises_proposals_error() -> None:
    with pytest.raises(ProposalsError):
        renamed_rule("forbid", "good-name")


def test_renaming_never_leaks_a_python_unpack_message() -> None:
    with pytest.raises(ProposalsError, match=r"^--name 'nm' does not make a valid rule$"):
        renamed_rule("forbid", "nm")
