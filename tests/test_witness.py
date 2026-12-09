"""Witness: confirm a counterexample with the engine, save it as a trace, drop stale files.

Every test is pure in-memory or touches only tmp_path files, so each ends in milliseconds.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from agent_greenflag.examples.rules import REFUND_RULES
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.prove.properties import Property
from agent_greenflag.prove.witness import confirm, remove_stale, write_counterexample
from agent_greenflag.rules import parse_never, parse_rules
from agent_greenflag.traces import read_events
from agent_greenflag.workspace import SymlinkError

CAP = "forbid cap on refund when call.amount > 100\n"
VERDICT = Verdict(allowed=True, rule_ids=(), reason="x")


def _prop(clause: str) -> Property:
    tool, conditions = parse_never(clause, "<test>", 1)
    return Property("p1", "text", tool, conditions, 1)


def _event(tool: str, seq: int, **args: object) -> Event:
    return Event("s", seq, "2026-01-01T00:00:00Z", Call(tool, args), None, VERDICT)


def _linked_folder(tmp_path: Path) -> tuple[Path, Path]:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link = tmp_path / "link"
    link.symlink_to(elsewhere, target_is_directory=True)
    return link, elsewhere


NO_TERMS = (
    "refund when unseen terms_response where result.order == call.order and result.accepted == true"
)
SEVEN = "refund when sum refund.amount + call.amount > 120"


def _terms(order: int, seq: int) -> Event:
    result = {"order": order, "accepted": True}
    return Event("s", seq, "2026-01-01T00:00:00Z", Call("terms_response", {}), result, VERDICT)


PROP = _prop("refund when call.amount > 500")
GOOD = [_event("refund", 1, amount=50), _event("refund", 2, amount=600)]


def test_a_valid_counterexample_is_confirmed() -> None:
    assert confirm(parse_rules(CAP.replace("100", "1000")), PROP, GOOD)


def test_an_earlier_denied_call_is_not_confirmed() -> None:
    assert not confirm(parse_rules(CAP.replace("100", "10")), PROP, GOOD)


def test_a_property_that_does_not_fire_is_not_confirmed() -> None:
    events = [_event("refund", 1, amount=50), _event("refund", 2, amount=60)]
    assert not confirm(parse_rules(CAP), PROP, events)


def test_empty_events_are_not_confirmed() -> None:
    assert not confirm(parse_rules(CAP), PROP, [])


def test_a_final_call_denied_by_the_rules_is_not_confirmed() -> None:
    assert not confirm(parse_rules(CAP), PROP, GOOD)


def test_a_refund_without_terms_is_not_confirmed_when_the_rules_deny_it() -> None:
    prop = _prop(NO_TERMS)
    assert not confirm(parse_rules(REFUND_RULES), prop, [_event("refund", 1, order=1, amount=5)])


def test_a_final_call_to_another_tool_is_not_confirmed() -> None:
    events = [_event("refund", 1, amount=50), _event("lookup", 2, amount=600)]
    assert not confirm(parse_rules(CAP), PROP, events)


def test_seven_small_refunds_on_one_order_are_confirmed() -> None:
    events = [_terms(1, 1), *[_event("refund", n, order=1, amount=19) for n in range(2, 9)]]
    assert confirm(parse_rules(REFUND_RULES), _prop(SEVEN), events)


def test_two_refunds_on_different_orders_are_not_confirmed() -> None:
    events = [
        _terms(1, 1),
        _event("refund", 2, order=1, amount=19),
        _event("refund", 3, order=2, amount=19),
    ]
    assert not confirm(parse_rules(REFUND_RULES), _prop("refund when call.amount > 10"), events)


def test_terms_for_another_order_do_not_allow_a_refund() -> None:
    events = [_terms(2, 1), _event("refund", 2, order=1, amount=19)]
    assert not confirm(parse_rules(REFUND_RULES), _prop("refund when call.amount > 10"), events)


def test_the_written_file_reads_back_with_the_check_session(tmp_path: Path) -> None:
    path = write_counterexample(tmp_path / "out", "p1", GOOD)
    assert {e.session for e in read_events(path)} == {"check-p1"}


def test_the_written_file_carries_the_reason(tmp_path: Path) -> None:
    path = write_counterexample(tmp_path, "p1", GOOD)
    assert read_events(path)[0].verdict.reason == "counterexample from greenflag check"


def test_the_written_file_keeps_every_call(tmp_path: Path) -> None:
    path = write_counterexample(tmp_path, "p1", GOOD)
    assert [e.call for e in read_events(path)] == [e.call for e in GOOD]


def test_a_symlinked_folder_is_refused(tmp_path: Path) -> None:
    link, _ = _linked_folder(tmp_path)
    with pytest.raises(SymlinkError):
        write_counterexample(link, "p1", GOOD)


def test_nothing_is_written_through_a_symlinked_folder(tmp_path: Path) -> None:
    link, elsewhere = _linked_folder(tmp_path)
    with pytest.raises(SymlinkError):
        write_counterexample(link, "p1", GOOD)
    assert list(elsewhere.iterdir()) == []


def test_a_symlinked_target_is_refused(tmp_path: Path) -> None:
    (tmp_path / "p1.jsonl").symlink_to(tmp_path / "victim")
    with pytest.raises(SymlinkError):
        write_counterexample(tmp_path, "p1", GOOD)


def test_a_folder_that_is_a_file_is_refused(tmp_path: Path) -> None:
    (tmp_path / "out").write_text("x")
    with pytest.raises(NotADirectoryError):
        write_counterexample(tmp_path / "out", "p1", GOOD)


def test_no_temp_file_is_left_after_a_failure(tmp_path: Path) -> None:
    bad = Event("s", 1, "t", Call("refund", {"x": object()}), None, VERDICT)
    with pytest.raises(TypeError):
        write_counterexample(tmp_path, "p1", [bad])
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("bad_id", ["../x", "a/b", "", "a b"])
def test_a_bad_id_is_rejected(tmp_path: Path, bad_id: str) -> None:
    with pytest.raises(ValueError, match="bad property id"):
        write_counterexample(tmp_path, bad_id, GOOD)


def test_writing_again_replaces_the_file(tmp_path: Path) -> None:
    write_counterexample(tmp_path, "p1", GOOD)
    path = write_counterexample(tmp_path, "p1", GOOD[:1])
    assert len(read_events(path)) == 1


def test_remove_stale_deletes_an_existing_file(tmp_path: Path) -> None:
    path = write_counterexample(tmp_path, "p1", GOOD)
    remove_stale(tmp_path, "p1")
    assert not path.exists()


def test_remove_stale_reports_true_when_the_file_existed(tmp_path: Path) -> None:
    write_counterexample(tmp_path, "p1", GOOD)
    assert remove_stale(tmp_path, "p1") is True


def test_remove_stale_reports_false_when_nothing_was_there(tmp_path: Path) -> None:
    assert remove_stale(tmp_path, "p1") is False


def test_remove_stale_refuses_a_symlink(tmp_path: Path) -> None:
    (tmp_path / "p1.jsonl").symlink_to(tmp_path / "victim")
    with pytest.raises(SymlinkError):
        remove_stale(tmp_path, "p1")


def test_remove_stale_refuses_a_symlinked_folder(tmp_path: Path) -> None:
    link, _ = _linked_folder(tmp_path)
    with pytest.raises(SymlinkError):
        remove_stale(link, "p1")


def test_remove_stale_rejects_a_bad_id(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="bad property id"):
        remove_stale(tmp_path, "../x")


def test_remove_stale_refuses_a_directory(tmp_path: Path) -> None:
    (tmp_path / "p1.jsonl").mkdir()
    with pytest.raises(IsADirectoryError):
        remove_stale(tmp_path, "p1")


def test_no_temp_file_is_left_when_the_replace_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(src: object, dst: object) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="replace failed"):
        write_counterexample(tmp_path, "p1", GOOD)
    assert list(tmp_path.iterdir()) == []
