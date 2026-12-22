"""Public issue 4: `check` says when a property holds only because its tool can never run."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_greenflag.examples.refunds import PROPERTIES, TOOLS
from agent_greenflag.examples.rules import REFUND_RULES
from agent_greenflag.prove import check, witness
from agent_greenflag.prove.properties import Property
from agent_greenflag.prove.solver import Found, NotFound, Unknown

BLANKET = 'forbid stop on refund say "disabled"'
WARNING = "warn refund: no allowed refund call within depth 3, so every property on it holds"


def _project(root: Path, *extra: str) -> Path:
    (root / "rules").mkdir()
    (root / "rules" / "refunds.dw").write_text(REFUND_RULES + "\n")
    for number, rule in enumerate(extra):
        (root / "rules" / f"extra{number}.dw").write_text(rule + "\n")
    (root / "properties.yaml").write_text(PROPERTIES)
    (root / "tools.yaml").write_text(TOOLS)
    return root


def _run(root: Path, capsys: pytest.CaptureFixture[str], timeout: str = "30") -> tuple[int, str]:
    code = check.run_check(
        [
            "--rules", str(root / "rules"),
            "--properties", str(root / "properties.yaml"),
            "--tools", str(root / "tools.yaml"),
            "--out", str(root / "found"),
            "--depth", "3",
            "--timeout", timeout,
        ]
    )  # fmt: skip
    return code, capsys.readouterr().out


def _inputs(root: Path) -> check.Inputs:
    return check.load_inputs(root / "rules", root / "properties.yaml", root / "tools.yaml")


class TestTheStarterRules:
    def test_refund_is_reachable_and_the_engine_confirms_it(self, tmp_path: Path) -> None:
        inputs = _inputs(_project(tmp_path))
        outcome = check.reachable(inputs, "refund", 3, 30.0)
        assert isinstance(outcome, Found)
        target = Property("reach-refund", "reachability", "refund", (), 0)
        assert witness.confirm(inputs.rules, target, outcome.events)

    def test_check_prints_no_warning(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        code, out = _run(_project(tmp_path), capsys)
        assert code == 0
        assert "warn" not in out


class TestABlanketProhibition:
    def test_the_safety_verdicts_stay_and_refund_is_reported_unreachable(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        code, out = _run(_project(tmp_path, BLANKET), capsys)
        assert code == 0
        assert out.count("ok   ") == 4
        assert WARNING in out

    def test_the_warning_comes_once_per_tool_before_the_notes(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _, out = _run(_project(tmp_path, BLANKET), capsys)
        lines = out.splitlines()
        warnings = [index for index, line in enumerate(lines) if line.startswith("warn ")]
        assert len(warnings) == 1
        assert lines[warnings[0] + 1].startswith("note: ")

    def test_the_search_says_not_found(self, tmp_path: Path) -> None:
        outcome = check.reachable(_inputs(_project(tmp_path, BLANKET)), "refund", 3, 30.0)
        assert isinstance(outcome, NotFound)


class TestAnUndecidedSearchIsNeverUnreachable:
    def test_a_timeout_warns_that_it_could_not_tell(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(check, "reachable", lambda *_: Unknown("timeout"))
        code, out = _run(_project(tmp_path), capsys)
        assert code == 0
        assert "warn refund: could not tell whether refund can run within depth 3 (timeout)" in out
        assert "no allowed refund call" not in out

    def test_an_unconfirmed_example_is_unknown(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(witness, "confirm", lambda *_: False)
        outcome = check.reachable(_inputs(_project(tmp_path)), "refund", 3, 30.0)
        assert isinstance(outcome, Unknown)

    def test_an_error_in_the_search_is_a_warning_not_a_crash(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(*_: object) -> None:
            raise RuntimeError("x")

        monkeypatch.setattr(check, "reachable", boom)
        code, out = _run(_project(tmp_path), capsys)
        assert code == 0
        assert "(unexpected error RuntimeError)" in out
