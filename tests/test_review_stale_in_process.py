"""run_review, called in process: a proposal whose rule became enforced is refused (T52)."""

from __future__ import annotations

import io
import shutil
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import NamedTuple

import pytest

from agent_greenflag.cli import STARTERS
from agent_greenflag.init import run_init
from agent_greenflag.learn.command import run_learn
from agent_greenflag.learn.proposals import read_proposals
from agent_greenflag.learn.review import STALE_PROPOSAL, run_review

HEALTH = "unseen health_check where arg.service == call.service"
TICKET = "unseen ticket_lookup where arg.service == call.service"
ENFORCED = (
    "forbid rollback-needs-health on rollback when "
    f"{HEALTH} "
    'say "check health of {call.service} first."\n'
)


class Run(NamedTuple):
    code: int
    err: str


@pytest.fixture(scope="module")
def learned_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("template")
    with chdir(root), redirect_stdout(io.StringIO()):
        run_init(["oncall"], STARTERS, root)
        run_learn(["traces/"])
    return root


@pytest.fixture
def stale(learned_template: Path, tmp_path: Path) -> tuple[Path, Run]:
    root = tmp_path / "work"
    shutil.copytree(learned_template, root)
    pid = next(p.id for p in read_proposals(root) if HEALTH in p.rule)
    with (root / "rules" / "oncall.dw").open("a") as handle:
        handle.write(ENFORCED)
    err = io.StringIO()
    with chdir(root), redirect_stdout(io.StringIO()), redirect_stderr(err):
        code = run_review(["approve", pid, "--by", "ana"])
    return root, Run(code, err.getvalue())


def test_stale_approval_exits_two(stale: tuple[Path, Run]) -> None:
    assert stale[1].code == 2


def test_stale_approval_prints_only_the_re_run_line(stale: tuple[Path, Run]) -> None:
    assert stale[1].err.splitlines() == [STALE_PROPOSAL]


def test_stale_approval_records_no_decision(stale: tuple[Path, Run]) -> None:
    assert not (stale[0] / "proposals" / "decisions.jsonl").exists()


def test_stale_approval_writes_no_learned_rule(stale: tuple[Path, Run]) -> None:
    assert not (stale[0] / "rules" / "learned.dw").exists()


def test_the_line_names_the_re_run_command() -> None:
    assert STALE_PROPOSAL == ("rules changed since this proposal, re-run greenflag learn traces/")


@pytest.fixture
def worked(learned_template: Path, tmp_path: Path) -> Path:
    root = tmp_path / "work"
    shutil.copytree(learned_template, root)
    return root


def _approve(root: Path, needle: str) -> Run:
    pid = next(p.id for p in read_proposals(root) if needle in p.rule)
    err = io.StringIO()
    with chdir(root), redirect_stdout(io.StringIO()), redirect_stderr(err):
        code = run_review(["approve", pid, "--by", "ana"])
    return Run(code, err.getvalue())


def test_a_second_proposal_from_the_same_run_still_approves(worked: Path) -> None:
    _approve(worked, HEALTH)
    assert _approve(worked, TICKET).code == 0


def test_an_edit_to_a_rule_file_makes_the_next_approval_refuse(worked: Path) -> None:
    _approve(worked, HEALTH)
    with (worked / "rules" / "oncall.dw").open("a") as handle:
        handle.write("forbid extra-rule on nothing\n")
    assert _approve(worked, TICKET).err.splitlines() == [STALE_PROPOSAL]


def test_a_comment_only_edit_before_the_first_approval_still_approves(worked: Path) -> None:
    with (worked / "rules" / "oncall.dw").open("a") as handle:
        handle.write("# edited\n\n   \n")
    assert _approve(worked, HEALTH).code == 0


def test_a_real_rule_edit_before_the_first_approval_refuses(worked: Path) -> None:
    with (worked / "rules" / "oncall.dw").open("a") as handle:
        handle.write("forbid extra-rule on nothing\n")
    assert _approve(worked, HEALTH).err.splitlines() == [STALE_PROPOSAL]
