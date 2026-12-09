"""run_review, called in process: list, approve, reject. The console script is T49."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from agent_greenflag.cli import STARTERS
from agent_greenflag.console_script import CONSOLE_SCRIPT
from agent_greenflag.init import run_init
from agent_greenflag.learn import review
from agent_greenflag.learn.command import run_learn
from agent_greenflag.learn.proposals import (
    Decision,
    ProposalsError,
    append_decision,
    decide_once,
    new_decision,
    read_decisions,
    read_proposals,
    renamed_rule,
)
from agent_greenflag.learn.review import run_review
from agent_greenflag.learn.verify import VerifyResult, verify_rule
from agent_greenflag.workspace import (
    AlreadyPresentError,
    LearnedRuleError,
    RuleConflictError,
    add_learned_rule,
)

FIXED_TIME = "2026-01-02T03:04:05Z"
HEALTH = "unseen health_check where arg.service == call.service"
RESTART = "count restart where arg.service == call.service >= 3"


class Run(NamedTuple):
    code: int
    out: str
    err: str


def _review(root: Path, *args: str) -> Run:
    out, err = io.StringIO(), io.StringIO()
    with chdir(root), redirect_stdout(out), redirect_stderr(err):
        code = run_review(args, clock=lambda: FIXED_TIME, login=lambda: "os-login")
    return Run(code, out.getvalue(), err.getvalue())


@pytest.fixture(scope="module")
def learned_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("template")
    with chdir(root), redirect_stdout(io.StringIO()):
        run_init(["oncall"], STARTERS, root)
        run_learn(["traces/"])
    return root


@pytest.fixture
def root(learned_template: Path, tmp_path: Path) -> Path:
    target = tmp_path / "work"
    shutil.copytree(learned_template, target)
    return target


def refuse(*_args: object) -> Path:
    raise LearnedRuleError("disk full")


def _id(root: Path, needle: str) -> str:
    return next(p.id for p in read_proposals(root) if needle in p.rule)


def _decisions(root: Path) -> list[dict[str, Any]]:
    path = root / "proposals" / "decisions.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_listing_exits_zero(root: Path) -> None:
    assert _review(root).code == 0


def test_listing_names_every_open_id(root: Path) -> None:
    ids = sorted(line for line in _review(root).out.splitlines() if line.startswith("learned-"))
    assert ids == sorted(p.id for p in read_proposals(root))


def test_listing_without_proposals_says_what_to_run(tmp_path: Path) -> None:
    assert _review(tmp_path).out.splitlines() == [review.NO_PROPOSALS]


def test_approve_exits_zero(root: Path) -> None:
    assert _review(root, "approve", _id(root, HEALTH), "--by", "ana").code == 0


def test_approve_writes_the_rule(root: Path) -> None:
    _review(root, "approve", _id(root, HEALTH), "--by", "ana")
    assert HEALTH in (root / "rules" / "learned.dw").read_text()


def test_approve_starts_the_file_with_the_version_line(root: Path) -> None:
    _review(root, "approve", _id(root, HEALTH), "--by", "ana")
    assert (root / "rules" / "learned.dw").read_text().splitlines()[0] == "version 1"


def test_approve_records_who(root: Path) -> None:
    _review(root, "approve", _id(root, HEALTH), "--by", "ana")
    assert _decisions(root)[0]["who"] == "ana"


def test_approve_records_when_from_the_clock(root: Path) -> None:
    _review(root, "approve", _id(root, HEALTH), "--by", "ana")
    assert _decisions(root)[0]["when"] == FIXED_TIME


def test_approve_records_the_decision(root: Path) -> None:
    _review(root, "approve", _id(root, HEALTH), "--by", "ana")
    assert _decisions(root)[0]["decision"] == "approved"


def test_approve_without_by_uses_the_login(root: Path) -> None:
    _review(root, "approve", _id(root, HEALTH))
    assert _decisions(root)[0]["who"] == "os-login"


def test_an_approved_id_leaves_the_list(root: Path) -> None:
    pid = _id(root, HEALTH)
    _review(root, "approve", pid, "--by", "ana")
    assert pid not in _review(root).out


def test_approving_twice_says_already_approved(root: Path) -> None:
    pid = _id(root, HEALTH)
    _review(root, "approve", pid, "--by", "ana")
    assert "already approved" in _review(root, "approve", pid, "--by", "ana").out


def test_approving_twice_exits_zero(root: Path) -> None:
    pid = _id(root, HEALTH)
    _review(root, "approve", pid, "--by", "ana")
    assert _review(root, "approve", pid, "--by", "ana").code == 0


def test_approving_twice_logs_one_decision(root: Path) -> None:
    pid = _id(root, HEALTH)
    _review(root, "approve", pid, "--by", "ana")
    _review(root, "approve", pid, "--by", "ana")
    assert len(_decisions(root)) == 1


def test_reject_records_the_decision(root: Path) -> None:
    _review(root, "reject", _id(root, RESTART), "--by", "ana")
    assert _decisions(root)[0]["decision"] == "rejected"


def test_reject_records_who_and_when(root: Path) -> None:
    _review(root, "reject", _id(root, RESTART), "--by", "ana")
    assert (_decisions(root)[0]["who"], _decisions(root)[0]["when"]) == ("ana", FIXED_TIME)


def test_reject_writes_no_rule(root: Path) -> None:
    _review(root, "reject", _id(root, RESTART), "--by", "ana")
    assert not (root / "rules" / "learned.dw").exists()


def test_an_unknown_id_exits_two(root: Path) -> None:
    assert _review(root, "approve", "nope").code == 2


def test_an_unknown_id_is_one_stderr_line(root: Path) -> None:
    assert len(_review(root, "reject", "nope").err.splitlines()) == 1


def test_an_unknown_id_is_named(root: Path) -> None:
    assert "nope" in _review(root, "reject", "nope").err


def test_a_control_character_in_by_exits_two(root: Path) -> None:
    assert _review(root, "approve", _id(root, HEALTH), "--by", "a\x1bb").code == 2


def test_a_control_character_in_by_writes_no_rule(root: Path) -> None:
    _review(root, "approve", _id(root, HEALTH), "--by", "a\x1bb")
    assert not (root / "rules" / "learned.dw").exists()


def test_a_bidi_character_in_by_exits_two(root: Path) -> None:
    assert _review(root, "reject", _id(root, HEALTH), "--by", "a‮b").code == 2


def test_a_rules_file_instead_of_a_folder_exits_two(root: Path) -> None:
    first = next((root / "rules").glob("*.dw"))
    pid = _id(root, HEALTH)
    assert _review(root, "approve", pid, "--rules", str(first), "--by", "ana").code == 2


def test_a_rules_file_instead_of_a_folder_logs_nothing(root: Path) -> None:
    first = next((root / "rules").glob("*.dw"))
    _review(root, "approve", _id(root, HEALTH), "--rules", str(first), "--by", "ana")
    assert read_decisions(root) == []


def _enforce_elsewhere(root: Path, pid: str) -> None:
    """Add the proposal's rule under another id, so the proposal is now redundant."""
    rule = next(p.rule for p in read_proposals(root) if p.id == pid)
    (root / "rules" / "extra.dw").write_text(rule.replace(pid, "by-hand") + "\n")


def test_a_proposal_that_no_longer_verifies_exits_two(root: Path) -> None:
    pid = _id(root, HEALTH)
    _enforce_elsewhere(root, pid)
    assert _review(root, "approve", pid, "--by", "ana").code == 2


def test_a_proposal_that_no_longer_verifies_logs_no_decision(root: Path) -> None:
    pid = _id(root, HEALTH)
    _enforce_elsewhere(root, pid)
    _review(root, "approve", pid, "--by", "ana")
    assert read_decisions(root) == []


def test_a_failed_verification_logs_no_decision(root: Path) -> None:
    (root / "properties.yaml").write_text("not: [valid")
    _review(root, "approve", _id(root, HEALTH), "--by", "ana")
    assert read_decisions(root) == []


def test_a_failed_rule_write_is_listed_as_approved_not_applied(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(review, "add_learned_rule", refuse)
    pid = _id(root, HEALTH)
    _review(root, "approve", pid, "--by", "ana")
    assert f"{pid}  approved, not applied" in _review(root).out.splitlines()


def test_a_failed_rule_write_exits_two(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(review, "add_learned_rule", refuse)
    assert _review(root, "approve", _id(root, HEALTH), "--by", "ana").code == 2


def test_approving_again_after_a_failed_write_applies_the_rule(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _id(root, HEALTH)
    with monkeypatch.context() as patch:
        patch.setattr(review, "add_learned_rule", refuse)
        _review(root, "approve", pid, "--by", "ana")
    _review(root, "approve", pid, "--by", "ana")
    assert HEALTH in (root / "rules" / "learned.dw").read_text()


def test_rejecting_an_approved_proposal_exits_two(root: Path) -> None:
    pid = _id(root, HEALTH)
    _review(root, "approve", pid, "--by", "ana")
    assert _review(root, "reject", pid, "--by", "ana").code == 2


def test_approving_a_rejected_proposal_exits_two(root: Path) -> None:
    pid = _id(root, HEALTH)
    _review(root, "reject", pid, "--by", "ana")
    assert _review(root, "approve", pid, "--by", "ana").code == 2


def test_approving_a_rejected_proposal_writes_no_rule(root: Path) -> None:
    pid = _id(root, HEALTH)
    _review(root, "reject", pid, "--by", "ana")
    _review(root, "approve", pid, "--by", "ana")
    assert not (root / "rules" / "learned.dw").exists()


def test_rejecting_twice_says_already_rejected(root: Path) -> None:
    pid = _id(root, RESTART)
    _review(root, "reject", pid, "--by", "ana")
    assert "already rejected" in _review(root, "reject", pid, "--by", "bo").out


def test_rejecting_twice_logs_one_decision(root: Path) -> None:
    pid = _id(root, RESTART)
    _review(root, "reject", pid, "--by", "ana")
    _review(root, "reject", pid, "--by", "bo")
    assert len(_decisions(root)) == 1


def test_approve_stores_the_verification_verdicts(root: Path) -> None:
    _review(root, "approve", _id(root, HEALTH), "--by", "ana")
    assert set(_decisions(root)[0]["verification"].values()) == {"proved"}


def _tamper_after_failed_write(root: Path, monkeypatch: pytest.MonkeyPatch) -> Run:
    pid = _id(root, HEALTH)
    with monkeypatch.context() as patch:
        patch.setattr(review, "add_learned_rule", refuse)
        _review(root, "approve", pid, "--by", "ana")
    file = root / "proposals" / f"{pid}.json"
    record = json.loads(file.read_text())
    record["rule"] = record["rule"].split(" when ")[0]
    file.write_text(json.dumps(record, sort_keys=True))
    return _review(root, "approve", pid, "--by", "ana")


def test_a_tampered_proposal_is_refused_on_retry(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _tamper_after_failed_write(root, monkeypatch).code == 2


def test_a_tampered_proposal_writes_no_rule_on_retry(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tamper_after_failed_write(root, monkeypatch)
    assert not (root / "rules" / "learned.dw").exists()


def _reject_during_verification(root: Path, monkeypatch: pytest.MonkeyPatch, pid: str) -> None:
    real = verify_rule

    def racing(*args: Any, **kwargs: Any) -> VerifyResult:
        proposal = next(p for p in read_proposals(root) if p.id == pid)
        append_decision(root, new_decision(proposal, "rejected", "bo", clock=lambda: FIXED_TIME))
        return real(*args, **kwargs)

    monkeypatch.setattr("agent_greenflag.learn.review.verify_rule", racing)


def test_a_reject_during_verification_refuses_the_approve(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _id(root, HEALTH)
    _reject_during_verification(root, monkeypatch, pid)
    assert _review(root, "approve", pid, "--by", "ana").code == 2


def test_a_reject_during_verification_writes_no_rule(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _id(root, HEALTH)
    _reject_during_verification(root, monkeypatch, pid)
    _review(root, "approve", pid, "--by", "ana")
    assert not (root / "rules" / "learned.dw").exists()


def test_concurrent_decisions_leave_one_line(root: Path) -> None:
    proposal = read_proposals(root)[0]
    barrier = threading.Barrier(8)

    def decide(who: str) -> tuple[Decision, bool]:
        barrier.wait()
        return decide_once(root, new_decision(proposal, "approved", who, clock=lambda: FIXED_TIME))

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(decide, [f"user{n}" for n in range(8)]))
    assert len(_decisions(root)) == 1


def test_rules_before_the_subcommand_is_used(root: Path) -> None:
    alt = root / "alt"
    shutil.copytree(root / "rules", alt)
    _review(root, "--rules", "alt", "approve", _id(root, HEALTH), "--by", "ana")
    assert [(alt / "learned.dw").exists(), (root / "rules" / "learned.dw").exists()] == [
        True,
        False,
    ]


def test_rules_after_the_subcommand_is_used(root: Path) -> None:
    alt = root / "alt"
    shutil.copytree(root / "rules", alt)
    _review(root, "approve", _id(root, HEALTH), "--by", "ana", "--rules", "alt")
    assert [(alt / "learned.dw").exists(), (root / "rules" / "learned.dw").exists()] == [
        True,
        False,
    ]


def test_a_depth_out_of_range_exits_two(root: Path) -> None:
    assert _review(root, "approve", _id(root, HEALTH), "--depth", "0").code == 2


def test_rejecting_twice_by_the_same_person_says_already_rejected(root: Path) -> None:
    pid = _id(root, RESTART)
    _review(root, "reject", pid, "--by", "ana")
    assert _review(root, "reject", pid, "--by", "ana").out.strip() == f"{pid} is already rejected"


def test_a_repeat_decision_reports_it_was_not_written(root: Path) -> None:
    proposal = read_proposals(root)[0]
    decision = new_decision(proposal, "rejected", "ana", clock=lambda: FIXED_TIME)
    decide_once(root, decision)
    assert decide_once(root, decision)[1] is False


def test_approve_with_no_rules_folder_names_init(tmp_path: Path, root: Path) -> None:
    run = _review(root, "approve", _id(root, RESTART), "--rules", "nope", "--by", "ana")
    assert run.err.strip() == (
        "greenflag review: rules not found. Run 'greenflag init refunds', 'coding' or "
        "'oncall' here, or pass --rules PATH."
    )


def test_approve_with_no_rules_folder_exits_two(root: Path) -> None:
    assert _review(root, "approve", _id(root, RESTART), "--rules", "nope", "--by", "ana").code == 2


def test_listing_with_no_rules_folder_names_init(root: Path) -> None:
    assert _review(root, "--rules", "nope").err.strip() == (
        "greenflag review: rules not found. Run 'greenflag init refunds', 'coding' or "
        "'oncall' here, or pass --rules PATH."
    )


def test_listing_with_no_rules_folder_exits_two(root: Path) -> None:
    assert _review(root, "--rules", "nope").code == 2


def test_the_listing_ends_with_the_approve_hint(root: Path) -> None:
    assert _review(root).out.splitlines()[-1] == (
        "Approve with: greenflag review approve ID --by NAME"
    )


def test_an_empty_listing_has_no_approve_hint(root: Path) -> None:
    for proposal in read_proposals(root):
        _review(root, "reject", proposal.id, "--by", "ana")
    assert "Approve with" not in _review(root).out


def test_listing_with_no_proposals_and_no_rules_still_says_what_to_run(tmp_path: Path) -> None:
    assert _review(tmp_path, "--rules", "nope").out.splitlines() == [review.NO_PROPOSALS]


def _named(root: Path, name: str, who: str = "ana") -> Run:
    return _review(root, "approve", _id(root, HEALTH), "--by", who, "--name", name)


def test_named_approval_writes_the_rule_under_the_name(root: Path) -> None:
    _named(root, "health-first")
    assert "forbid health-first on rollback" in (root / "rules" / "learned.dw").read_text()


def test_named_approval_keeps_the_proposal_id_out_of_the_rules(root: Path) -> None:
    _named(root, "health-first")
    assert _id(root, HEALTH) not in (root / "rules" / "learned.dw").read_text()


def test_named_approval_logs_the_chosen_name(root: Path) -> None:
    _named(root, "health-first")
    assert _decisions(root)[0]["name"] == "health-first"


def test_named_approval_says_what_it_was_named(root: Path) -> None:
    assert " as health-first (by ana)" in _named(root, "health-first").out


def test_the_named_rule_equals_the_proposal_apart_from_the_id() -> None:
    rule = "forbid old-id on rollback when unseen health_check where arg.service == call.service"
    assert renamed_rule(rule, "new-id") == rule.replace("old-id", "new-id")


@pytest.mark.parametrize("bad", ["1x", "has space", "a" * 65, "x‮y", "a;b", ""])
def test_a_malformed_name_is_refused(bad: str) -> None:
    with pytest.raises(ProposalsError):
        renamed_rule("forbid old-id on rollback", bad)


def test_a_malformed_name_exits_two(root: Path) -> None:
    assert _named(root, "no way").code == 2


def test_a_name_already_used_by_a_loaded_rule_exits_two(root: Path) -> None:
    assert _named(root, "rollback-needs-a-version").code == 2


def test_a_name_already_used_writes_no_decision(root: Path) -> None:
    _named(root, "rollback-needs-a-version")
    assert not (root / "proposals" / "decisions.jsonl").exists()


def test_a_name_used_by_an_earlier_learned_rule_exits_two(root: Path) -> None:
    _review(root, "approve", _id(root, RESTART), "--by", "ana", "--name", "shared")
    assert _named(root, "shared").code == 2


def test_approving_again_with_the_same_name_says_already_approved(root: Path) -> None:
    _named(root, "health-first")
    assert _named(root, "health-first").out.strip().endswith("is already approved")


def test_approving_again_with_another_name_exits_two(root: Path) -> None:
    _named(root, "health-first")
    assert _named(root, "other-name").code == 2


def test_approving_again_with_another_name_names_the_first(root: Path) -> None:
    _named(root, "health-first")
    assert "already approved as health-first" in _named(root, "other-name").err


def test_reject_does_not_accept_a_name(root: Path) -> None:
    with pytest.raises(SystemExit) as stopped:
        _review(root, "reject", _id(root, HEALTH), "--name", "x")
    assert stopped.value.code == 2


def test_the_list_counts_a_renamed_rule_as_applied(root: Path) -> None:
    _named(root, "health-first")
    assert _id(root, HEALTH) not in _review(root).out


def _approve_a_but_fail_to_write(root: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(review, "add_learned_rule", refuse)
        _review(root, "approve", _id(root, HEALTH), "--by", "ana", "--name", name)


def test_a_name_equal_to_another_proposals_id_exits_two(root: Path) -> None:
    assert _named(root, _id(root, RESTART)).code == 2


def test_a_name_equal_to_another_proposals_id_writes_no_decision(root: Path) -> None:
    _named(root, _id(root, RESTART))
    assert not (root / "proposals" / "decisions.jsonl").exists()


def test_a_name_equal_to_an_approved_but_unwritten_id_exits_two(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _approve_a_but_fail_to_write(root, monkeypatch, "health-first")
    run = _review(root, "approve", _id(root, RESTART), "--by", "bo", "--name", _id(root, HEALTH))
    assert run.code == 2


def test_a_name_equal_to_an_approved_but_unwritten_name_exits_two(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _approve_a_but_fail_to_write(root, monkeypatch, "health-first")
    run = _review(root, "approve", _id(root, RESTART), "--by", "bo", "--name", "health-first")
    assert run.code == 2


def test_the_refused_second_name_is_not_recorded_as_approved(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _approve_a_but_fail_to_write(root, monkeypatch, "health-first")
    _review(root, "approve", _id(root, RESTART), "--by", "bo", "--name", "health-first")
    assert [made["id"] for made in _decisions(root)] == [_id(root, HEALTH)]


def _conflict(*_args: object) -> Path:
    raise RuleConflictError("rule id 'x' is already used in learned.dw by a different rule")


def test_a_rule_conflict_exits_two_with_one_line(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(review, "add_learned_rule", _conflict)
    run = _review(root, "approve", _id(root, HEALTH), "--by", "ana")
    assert (run.code, len(run.err.splitlines())) == (2, 1)


def test_a_stored_rule_with_the_same_id_but_another_body_is_a_conflict(tmp_path: Path) -> None:
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "learned.dw").write_text("version 1\nforbid x on rollback\n")
    with pytest.raises(RuleConflictError):
        add_learned_rule(rules, "x", "forbid x on restart")


def test_the_same_rule_under_the_same_id_is_already_present(tmp_path: Path) -> None:
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "learned.dw").write_text("version 1\n\nforbid x on rollback\n")
    with pytest.raises(AlreadyPresentError):
        add_learned_rule(rules, "x", "forbid x on rollback")


def _race_for_one_name(root: Path) -> list[int]:
    """Two real processes approve different proposals under one --name. z3 is not thread-safe."""
    procs = [
        subprocess.Popen(
            [str(CONSOLE_SCRIPT), "review", "approve", _id(root, needle), "--by", "ana"]
            + ["--name", "shared"],
            cwd=root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for needle in (HEALTH, RESTART)
    ]
    return sorted(proc.wait(timeout=120) for proc in procs)


def test_two_approvals_racing_for_one_name_leave_one_winner(root: Path) -> None:
    assert _race_for_one_name(root) == [0, 2]


def test_the_racing_loser_is_not_recorded_as_approved(root: Path) -> None:
    _race_for_one_name(root)
    assert len(_decisions(root)) == 1


def test_a_case_variant_of_a_loaded_rule_id_exits_two(root: Path) -> None:
    assert _named(root, "ROLLBACK-NEEDS-A-VERSION").code == 2


def test_a_case_variant_of_another_proposals_id_exits_two(root: Path) -> None:
    assert _named(root, _id(root, RESTART).upper().replace("LEARNED", "learned")).code == 2


def test_a_case_variant_of_a_decided_name_exits_two(root: Path) -> None:
    _review(root, "approve", _id(root, RESTART), "--by", "ana", "--name", "shared")
    assert _named(root, "SHARED").code == 2


def test_a_case_variant_refusal_writes_no_decision(root: Path) -> None:
    _named(root, "Rollback-Needs-A-Version")
    assert not (root / "proposals" / "decisions.jsonl").exists()


def test_a_rule_conflict_after_the_decision_says_the_decision_was_recorded(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(review, "add_learned_rule", _conflict)
    run = _review(root, "approve", _id(root, HEALTH), "--by", "ana")
    assert run.err.startswith("greenflag review: decision recorded but the rule was not written:")


def test_a_plain_approval_whose_id_is_a_decided_name_is_refused(root: Path) -> None:
    # a name taken before this proposal existed, as a later learn run can produce
    earlier = next(p for p in read_proposals(root) if RESTART in p.rule)
    append_decision(root, new_decision(earlier, "approved", "ana", name=_id(root, HEALTH)))
    assert _review(root, "approve", _id(root, HEALTH), "--by", "bo").code == 2
