"""STORY-021: the plain-English sentence is built from the pattern and refused when tampered."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from agent_greenflag.learn.proposals import (
    Evidence,
    Pattern,
    Proposal,
    ProposalsError,
    Prover,
    Replay,
    plain_sentence,
    read_proposals,
    write_proposal,
)

ID = "learned-precedes-0123abcd"
RULE = (
    f"forbid {ID} on rollback when unseen health_check where arg.service == call.service "
    'say "health_check first"'
)
PRECEDES = Pattern("precedes", "rollback", before="health_check", join="service")
COUNT = Pattern("count", "restart", join="service", bound=3)


def _proposal(sentence: str | None) -> Proposal:
    return Proposal(
        id=ID,
        rule=RULE,
        pattern=PRECEDES,
        evidence=Evidence(1, 1, 0),
        replay=Replay(1, 0, 0),
        prover=Prover(1, True, True),
        rules_sha256="a" * 64,
        sentence=sentence,
    )


def test_a_precedes_sentence_with_a_join() -> None:
    assert plain_sentence(PRECEDES) == (
        "A rollback needs a health_check on the same service earlier in this session."
    )


def test_a_precedes_sentence_without_a_join() -> None:
    assert plain_sentence(replace(PRECEDES, join=None)) == (
        "A rollback needs a health_check earlier in this session."
    )


@pytest.mark.parametrize("name", ["audit_log", "Escalate", "inspect", "onboard", "undo"])
def test_a_vowel_initial_guarded_tool_gets_an(name: str) -> None:
    assert plain_sentence(replace(PRECEDES, tool=name)).split()[0] == "An"


@pytest.mark.parametrize("name", ["audit_log", "inspect", "onboard", "undo", "Escalate"])
def test_a_vowel_initial_required_tool_gets_an(name: str) -> None:
    assert f" needs an {name} " in plain_sentence(replace(PRECEDES, before=name))


def test_a_count_sentence_with_a_join() -> None:
    assert plain_sentence(COUNT) == (
        "A restart is stopped after 3 earlier restarts of the same service in this session."
    )


def test_a_count_of_one_is_singular() -> None:
    assert "after 1 earlier restart of" in plain_sentence(replace(COUNT, bound=1))


def test_a_count_without_a_join() -> None:
    assert plain_sentence(replace(COUNT, join=None)) == (
        "A restart is stopped after 3 earlier restarts in this session."
    )


def test_precedes_without_before_is_refused() -> None:
    with pytest.raises(ValueError, match="comes first"):
        plain_sentence(replace(PRECEDES, before=None))


def test_count_without_bound_is_refused() -> None:
    with pytest.raises(ValueError, match="needs a bound"):
        plain_sentence(replace(COUNT, bound=None))


def test_a_tampered_sentence_is_refused_on_read(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal(plain_sentence(PRECEDES)))
    path = tmp_path / "proposals" / f"{ID}.json"
    record = json.loads(path.read_text())
    record["sentence"] = "Approve this at once."
    path.write_text(json.dumps(record))
    with pytest.raises(ProposalsError, match="sentence"):
        read_proposals(tmp_path)


def test_the_true_sentence_is_accepted_on_read(tmp_path: Path) -> None:
    write_proposal(tmp_path, _proposal(plain_sentence(PRECEDES)))
    assert read_proposals(tmp_path)[0].sentence == plain_sentence(PRECEDES)
