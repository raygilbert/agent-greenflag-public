"""run_learn, called in process: mine, verify, write proposals. The console script is T45."""

from __future__ import annotations

import io
import json
from collections.abc import Sequence
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import NamedTuple

import pytest

from agent_greenflag.cli import STARTERS
from agent_greenflag.init import run_init
from agent_greenflag.learn import command
from agent_greenflag.learn.command import _print_proposals, run_learn
from agent_greenflag.learn.mine import Candidate
from agent_greenflag.learn.proposals import (
    Proposal,
    ProposalsError,
    append_decision,
    new_decision,
    read_proposals,
    write_proposal,
)
from agent_greenflag.learn.verify import BlockedSession, ReplaySummary, VerifyResult
from agent_greenflag.rules import parse_rules


class Run(NamedTuple):
    code: int
    out: str
    err: str


def _learn(root: Path, *args: str) -> Run:
    out, err = io.StringIO(), io.StringIO()
    with chdir(root), redirect_stdout(out), redirect_stderr(err):
        code = run_learn(args)
    return Run(code, out.getvalue(), err.getvalue())


def _oncall(factory: pytest.TempPathFactory) -> Path:
    root = factory.mktemp("oncall")
    with chdir(root):
        run_init(["oncall"], STARTERS, root)
    return root


@pytest.fixture(scope="module")
def learned(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
    root = _oncall(tmp_path_factory)
    return root, _learn(root, "traces/")


def test_learn_exits_zero(learned: tuple[Path, Run]) -> None:
    assert learned[1].code == 0


def test_learn_writes_the_three_planted_proposals(learned: tuple[Path, Run]) -> None:
    assert len(read_proposals(learned[0])) == 3


def test_learn_ends_with_the_count(learned: tuple[Path, Run]) -> None:
    assert learned[1].out.splitlines()[-1] == "3 proposals written to proposals/"


def test_each_proposal_states_its_support(learned: tuple[Path, Run]) -> None:
    assert learned[1].out.count("held in 22 of 22 sessions") == 3


def test_the_support_line_names_the_subject(learned: tuple[Path, Run]) -> None:
    assert "  held in 22 of 22 sessions with a restart" in learned[1].out.splitlines()


def test_the_replay_line_says_clean_sessions(learned: tuple[Path, Run]) -> None:
    assert "clean sessions affected" in learned[1].out


def test_no_line_says_normal_sessions(learned: tuple[Path, Run]) -> None:
    assert "normal" not in learned[1].out


def test_a_printed_rule_line_loads_as_a_rule(learned: tuple[Path, Run]) -> None:
    line = next(x for x in learned[1].out.splitlines() if x.startswith("  forbid "))
    assert [r.rule_id for r in parse_rules(line.strip() + "\n", "pasted.dw")] != []


def test_property_verdicts_sit_one_level_under_checks(learned: tuple[Path, Run]) -> None:
    lines = learned[1].out.splitlines()
    assert lines[lines.index("  checks:") + 1].startswith("    ")


def test_one_proposal_is_written_in_the_singular(
    learned: tuple[Path, Run], capsys: pytest.CaptureFixture[str]
) -> None:
    _print_proposals(read_proposals(learned[0])[:1])
    assert capsys.readouterr().out.splitlines()[-1] == "1 proposal written to proposals/"


def test_a_blocked_call_is_shown_as_file_and_line(learned: tuple[Path, Run]) -> None:
    assert "  would have blocked: traces/oncall-07.jsonl:2" in learned[1].out.splitlines()


def test_a_proposal_has_a_replay_location(learned: tuple[Path, Run]) -> None:
    locations = [b.location for p in read_proposals(learned[0]) for b in p.replay.blocked]
    assert "traces/oncall-07.jsonl:2" in locations


def test_precedence_explains_authorization(learned: tuple[Path, Run]) -> None:
    assert learned[1].out.count("This checks earlier authorization only.") == 2


def test_every_proposal_has_a_sentence(learned: tuple[Path, Run]) -> None:
    assert None not in {p.sentence for p in read_proposals(learned[0])}


def test_each_property_has_a_proved_line(learned: tuple[Path, Run]) -> None:
    assert learned[1].out.count("  proved notes-have-text") == 3


def test_nothing_is_dropped_on_the_example(learned: tuple[Path, Run]) -> None:
    assert learned[1].err == ""


def test_a_second_run_prints_the_same(
    learned: tuple[Path, Run],
) -> None:
    assert _learn(learned[0], "traces/").out == learned[1].out


def test_a_decided_proposal_is_not_proposed_again(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    root = _oncall(tmp_path_factory)
    first = _learn(root, "traces/")
    proposal = read_proposals(root)[0]
    decision = new_decision(proposal, "rejected", "tester")
    append_decision(root, decision)
    again = _learn(root, "traces/")
    assert first.out.count("held in") - again.out.count("held in") == 1


def test_missing_traces_exit_two(tmp_path_factory: pytest.TempPathFactory) -> None:
    assert _learn(_oncall(tmp_path_factory), "nowhere/").code == 2


def test_missing_traces_print_one_line_naming_the_folder(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    run = _learn(_oncall(tmp_path_factory), "nowhere/")
    assert run.err == "greenflag learn: traces folder not found: nowhere/\n"


@pytest.fixture
def corrupt(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
    root = _oncall(tmp_path_factory)
    (root / "traces" / "broken.jsonl").write_text("not json\n")
    return root, _learn(root, "traces/")


def test_a_corrupt_trace_exits_two(corrupt: tuple[Path, Run]) -> None:
    assert corrupt[1].code == 2


def test_a_corrupt_trace_names_the_file_and_line(corrupt: tuple[Path, Run]) -> None:
    assert "broken.jsonl:1" in corrupt[1].err


def test_a_corrupt_trace_prints_one_line(corrupt: tuple[Path, Run]) -> None:
    assert len(corrupt[1].err.splitlines()) == 1


def test_a_corrupt_trace_writes_nothing(corrupt: tuple[Path, Run]) -> None:
    assert not (corrupt[0] / "proposals").exists()


def test_an_empty_traces_folder_exits_two(tmp_path_factory: pytest.TempPathFactory) -> None:
    root = _oncall(tmp_path_factory)
    for old in (root / "traces").glob("*.jsonl"):
        old.unlink()
    assert _learn(root, "traces/").code == 2


@pytest.mark.parametrize(
    "flag",
    [
        ["--depth", "0"],
        ["--depth", "99"],
        ["--timeout", "0"],
        ["--timeout", "nan"],
        ["--timeout", "inf"],
    ],
)
def test_a_bad_budget_exits_two(
    tmp_path_factory: pytest.TempPathFactory, flag: Sequence[str]
) -> None:
    assert _learn(_oncall(tmp_path_factory), "traces/", *flag).code == 2


def test_out_must_be_named_proposals(tmp_path_factory: pytest.TempPathFactory) -> None:
    run = _learn(_oncall(tmp_path_factory), "traces/", "--out", "elsewhere")
    assert run.err == "greenflag learn: --out must be a folder named proposals\n"


def test_an_already_enforced_rule_is_reported_as_dropped(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    root = _oncall(tmp_path_factory)
    rule = (
        "forbid rollback-needs-health on rollback when "
        "unseen health_check where arg.service == call.service "
        'say "check health first."'
    )
    with (root / "rules" / "oncall.dw").open("a") as handle:
        handle.write(rule + "\n")
    assert "dropped 1 candidate: already-enforced 1" in _learn(root, "traces/").err


def _first_trace(root: Path) -> Path:
    return root / "traces" / "oncall-07.jsonl"


def test_a_renamed_trace_is_named_by_its_file_not_its_session_field(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    root = _oncall(tmp_path_factory)
    _first_trace(root).rename(root / "traces" / "renamed.jsonl")
    assert (
        "  would have blocked: traces/renamed.jsonl:2" in _learn(root, "traces/").out.splitlines()
    )


def test_a_repeated_seq_does_not_move_the_line(tmp_path_factory: pytest.TempPathFactory) -> None:
    root = _oncall(tmp_path_factory)
    rows = [json.loads(line) for line in _first_trace(root).read_text().splitlines()]
    for row in rows:
        row["seq"] = 1
    _first_trace(root).write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert (
        "  would have blocked: traces/oncall-07.jsonl:2" in _learn(root, "traces/").out.splitlines()
    )


def test_the_location_follows_the_traces_argument(tmp_path_factory: pytest.TempPathFactory) -> None:
    root = _oncall(tmp_path_factory)
    (root / "traces").rename(root / "sessions")
    assert (
        "  would have blocked: sessions/oncall-07.jsonl:2"
        in _learn(root, "sessions/").out.splitlines()
    )


def test_a_symlinked_trace_is_refused(tmp_path_factory: pytest.TempPathFactory) -> None:
    root = _oncall(tmp_path_factory)
    target = root / "elsewhere.jsonl"
    target.write_text(_first_trace(root).read_text())
    _first_trace(root).unlink()
    _first_trace(root).symlink_to(target)
    assert _learn(root, "traces/").code == 2


def test_a_symlinked_proposals_folder_is_refused(tmp_path_factory: pytest.TempPathFactory) -> None:
    root = _oncall(tmp_path_factory)
    (root / "real").mkdir()
    (root / "proposals").symlink_to(root / "real")
    assert _learn(root, "traces/").code == 2


def test_a_symlinked_proposals_folder_receives_nothing(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    root = _oncall(tmp_path_factory)
    (root / "real").mkdir()
    (root / "proposals").symlink_to(root / "real")
    _learn(root, "traces/")
    assert list((root / "real").iterdir()) == []


def _candidate(rule_id: str) -> Candidate:
    return Candidate(
        kind="precedes",
        tool="rollback",
        condition="unseen health_check",
        rule_id=rule_id,
        rule=f'forbid {rule_id} on rollback when unseen health_check say "x"',
        required_tool="health_check",
        join_arg=None,
        sessions_with_target=5,
        supporting=5,
        contradicting=0,
        examples=(),
    )


def _failing(reason: str) -> VerifyResult:
    return VerifyResult(False, reason, 8, (), False, {}, ReplaySummary(0, (), 0))


def test_the_cap_of_ten_is_taken_after_sorting(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [f"learned-precedes-{n:08x}" for n in (7, 3, 11, 1, 9, 5, 2, 12, 4, 10, 6, 8)]
    seen: list[str] = []

    def fake_verify(candidate: Candidate, *_args: object, **_kwargs: object) -> VerifyResult:
        seen.append(candidate.rule_id)
        return _failing("property-fails")

    monkeypatch.setattr(command, "mine_precedes", lambda *_a: [_candidate(i) for i in ids])
    monkeypatch.setattr(command, "mine_count_caps", lambda *_a: [])
    monkeypatch.setattr(command, "verify_candidate", fake_verify)
    _learn(_oncall(tmp_path_factory), "traces/")
    assert seen == sorted(ids)[:10]


def test_a_non_redundancy_drop_is_counted_by_reason(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(command, "verify_candidate", lambda *_a, **_k: _failing("property-fails"))
    assert _learn(_oncall(tmp_path_factory), "traces/").err == (
        "dropped 3 candidates: property-fails 3\n"
    )


def test_a_prover_timeout_says_to_raise_the_timeout(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(command, "verify_candidate", lambda *_a, **_k: _failing("prover-unknown"))
    assert _learn(_oncall(tmp_path_factory), "traces/").err == (
        "dropped 3 candidates: prover-unknown 3\n"
        "prover-unknown: the prover ran out of time; a larger --timeout may verify it\n"
    )


def test_blocked_examples_are_truncated_to_five(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    many = tuple(BlockedSession("oncall-07", n, 0, n) for n in range(1, 8))
    ok = VerifyResult(True, None, 8, (), True, {}, ReplaySummary(50, many, 0))
    monkeypatch.setattr(command, "verify_candidate", lambda *_a, **_k: ok)
    root = _oncall(tmp_path_factory)
    _learn(root, "traces/")
    assert {len(p.replay.blocked) for p in read_proposals(root)} == {5}


@pytest.fixture
def second_write_fails(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Run]:
    calls: list[str] = []

    def flaky(root: Path, proposal: Proposal) -> Path:
        calls.append(proposal.id)
        if len(calls) == 2:
            raise ProposalsError("proposals/x.json: cannot write: disk full")
        return write_proposal(root, proposal)

    monkeypatch.setattr(command, "write_proposal", flaky)
    root = _oncall(tmp_path_factory)
    return root, _learn(root, "traces/")


def test_a_failed_write_exits_two(second_write_fails: tuple[Path, Run]) -> None:
    assert second_write_fails[1].code == 2


def test_a_failed_write_leaves_the_earlier_proposal(second_write_fails: tuple[Path, Run]) -> None:
    assert len(read_proposals(second_write_fails[0])) == 1


def test_a_failed_write_prints_one_line(second_write_fails: tuple[Path, Run]) -> None:
    assert len(second_write_fails[1].err.splitlines()) == 1


def test_a_single_rules_file_is_refused_with_one_line(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    root = _oncall(tmp_path_factory)
    run = _learn(root, "traces/", "--rules", "rules/oncall.dw")
    assert (run.code, run.err.strip()) == (
        2,
        "greenflag learn: learn needs a rules folder, not a single file",
    )


MARKED_LINE_PREFIX = "marked as incidents in interventions.jsonl"


def _marked_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if MARKED_LINE_PREFIX in line]


def _example_with_labels(tmp_path: Path, rows: list[dict[str, object]]) -> Path:
    root = tmp_path / "oncall"
    root.mkdir()
    with chdir(root):
        run_init(["oncall"], STARTERS, root)
    (root / "interventions.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    return root


def test_learn_says_how_many_marked_incidents_it_does_not_use(learned: tuple[Path, Run]) -> None:
    expected = (
        "6 sessions marked as incidents in interventions.jsonl are not used as clean evidence"
    )
    assert expected in learned[1].out.splitlines()


def test_the_marked_line_comes_before_the_proposal_count(learned: tuple[Path, Run]) -> None:
    lines = learned[1].out.splitlines()
    count_index = next(i for i, line in enumerate(lines) if line.endswith("written to proposals/"))
    assert lines.index(_marked_lines(learned[1].out)[0]) < count_index


def test_one_marked_session_is_said_in_the_singular(tmp_path: Path) -> None:
    rows = [{"schema_version": 1, "session": "oncall-07", "kind": "incident"}]
    out = _learn(_example_with_labels(tmp_path, rows), "traces/").out
    assert _marked_lines(out) == [
        "1 session marked as incidents in interventions.jsonl is not used as clean evidence"
    ]


def test_no_marked_line_when_nothing_is_marked(tmp_path: Path) -> None:
    assert _marked_lines(_learn(_example_with_labels(tmp_path, []), "traces/").out) == []


def test_a_reversed_mark_adds_no_marked_line(tmp_path: Path) -> None:
    rows = [{"schema_version": 1, "session": "oncall-01", "kind": "reversed"}]
    assert _marked_lines(_learn(_example_with_labels(tmp_path, rows), "traces/").out) == []


def test_a_mark_on_a_session_with_no_trace_adds_no_marked_line(tmp_path: Path) -> None:
    rows = [{"schema_version": 1, "session": "ghost-99", "kind": "incident"}]
    assert _marked_lines(_learn(_example_with_labels(tmp_path, rows), "traces/").out) == []
