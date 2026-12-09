"""STORY-015: Maria loosens the refund rule; check shows how to abuse it, then proves the fix.

Entry points: the installed `greenflag` console script, and
prove.witness.confirm for the literal seven-$19 trace.
"""

from __future__ import annotations

import importlib
import json
import subprocess
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from agent_greenflag.console_script import CONSOLE_SCRIPT

SUBPROCESS_TIMEOUT_SECONDS = 120


class Run(NamedTuple):
    code: int
    out: str
    err: str

    @property
    def lines(self) -> list[str]:
        return self.out.splitlines()


def _run(root: Path, *args: str) -> Run:
    done = subprocess.run(
        [str(CONSOLE_SCRIPT), *args],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )
    return Run(done.returncode, done.stdout, done.stderr)


def _init(factory: pytest.TempPathFactory, example: str) -> Path:
    root = factory.mktemp(example)
    _run(root, "init", example)
    return root


TERMS = "unseen terms_response where result.order == call.order and result.accepted == true"

MARIA_PROPERTIES = f"""\
schema_version: 2
properties:
  - id: refund-over-20-needs-terms
    text: An order refunded more than 20 in total had its terms accepted.
    never: >-
      refund when sum refund.amount where arg.order == call.order
      + call.amount > 20 and {TERMS}
"""

LOOSENED = (
    f"forbid refund-needs-terms on refund when call.amount >= 20 and {TERMS} "
    'say "no accepted terms for order {call.order}. Show the terms first."'
)
ONE_SMALL_REFUND = (
    "forbid one-small-refund-per-order on refund when "
    f"count refund where arg.order == call.order >= 1 and {TERMS} "
    'say "only one refund under 20 per order without terms."'
)
CAP = "forbid refund-session-cap on refund when sum refund.amount + call.amount > 200"


def _saved_calls(root: Path) -> list[dict[str, Any]]:
    path = root / "counterexamples" / "refund-over-20-needs-terms.jsonl"
    return [json.loads(ln)["args"] for ln in path.read_text().splitlines()]


def _marias_folder(factory: pytest.TempPathFactory, *, fixed: bool) -> Path:
    root = _init(factory, "refunds")
    rules = [LOOSENED, CAP] + ([ONE_SMALL_REFUND] if fixed else [])
    (root / "rules" / "refunds.dw").write_text("\n".join(rules) + "\n")
    (root / "properties.yaml").write_text(MARIA_PROPERTIES)
    return root


class TestTheLoosenedRule:
    """Scenario: refund-needs-terms only applies from 20 up."""

    @pytest.fixture(scope="class")
    @classmethod
    def folder(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Run]:
        root = _marias_folder(tmp_path_factory, fixed=False)
        return root, _run(root, "check")

    def test_the_exit_code_is_one(self, folder: tuple[Path, Run]) -> None:
        assert folder[1].code == 1

    def test_the_property_fails_in_two_calls(self, folder: tuple[Path, Run]) -> None:
        assert any(
            ln.startswith("FAIL refund-over-20-needs-terms: counterexample in 2 calls")
            for ln in folder[1].lines
        )

    def test_the_counterexample_is_two_refunds_of_one_order(self, folder: tuple[Path, Run]) -> None:
        assert len({c["order"] for c in _saved_calls(folder[0])}) == 1

    def test_the_counterexample_refunds_are_each_under_twenty(
        self, folder: tuple[Path, Run]
    ) -> None:
        assert all(c["amount"] < 20 for c in _saved_calls(folder[0]))


class TestTheSevenNineteenDollarRefunds:
    """Scenario: the SPEC's literal trace of seven $19 refunds on order 1042."""

    @pytest.fixture(scope="class")
    @classmethod
    def verdict(cls, tmp_path_factory: pytest.TempPathFactory) -> bool:
        from agent_greenflag.model import Call, Event, Verdict
        from agent_greenflag.rules import load_rules

        root = _marias_folder(tmp_path_factory, fixed=False)
        props = importlib.import_module("agent_greenflag.prove.properties")
        witness = importlib.import_module("agent_greenflag.prove.witness")
        prop = props.load_properties(root / "properties.yaml")[0]
        allowed = Verdict(allowed=True, rule_ids=(), reason="")
        events = tuple(
            Event(
                session="check-refund-over-20-needs-terms",
                seq=n,
                ts="2026-12-03T00:00:00Z",
                call=Call("refund", {"order": "1042", "amount": 19}),
                result=None,
                verdict=allowed,
            )
            for n in range(1, 8)
        )
        return bool(witness.confirm(load_rules(root / "rules" / "refunds.dw"), prop, events))

    def test_the_rules_allow_every_call_and_the_property_breaks(self, verdict: bool) -> None:
        assert verdict is True


class TestLimitingTheExemption:
    """Scenario: a second rule allows one small refund per order without terms."""

    @pytest.fixture(scope="class")
    @classmethod
    def run(cls, tmp_path_factory: pytest.TempPathFactory) -> Run:
        return _run(_marias_folder(tmp_path_factory, fixed=True), "check")

    def test_the_exit_code_is_zero(self, run: Run) -> None:
        assert run.code == 0

    def test_the_property_proves_to_depth_eight(self, run: Run) -> None:
        assert any(
            ln.startswith("ok   refund-over-20-needs-terms: proved to depth 8") for ln in run.lines
        )
