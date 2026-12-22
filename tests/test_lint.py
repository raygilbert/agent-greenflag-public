"""Issue 31: `greenflag lint` finds policy and tool-model mistakes before a run or a proof."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agent_greenflag.cli import STARTERS, main
from agent_greenflag.examples.refunds import PROPERTIES, TOOLS
from agent_greenflag.examples.rules import REFUND_RULES
from agent_greenflag.prove import lint, lint_deep, policydiff
from agent_greenflag.prove.properties import Property
from agent_greenflag.prove.solver import Unknown, find_violation
from agent_greenflag.prove.tool_model import load_tools
from agent_greenflag.rules import RuleSyntaxError, parse_rules, scan_rules

TYPO = 'forbid typo on refund when call.amunt > 200 say "Check amount"'
SUBPROCESS_TIMEOUT_SECONDS = 120


def _workspace(root: Path, **extra: str) -> Path:
    """The refunds starter, plus one rules/<name>.dw file per keyword argument."""
    (root / "rules").mkdir()
    (root / "rules" / "refunds.dw").write_text(REFUND_RULES + "\n")
    for name, text in extra.items():
        (root / "rules" / f"{name}.dw").write_text(text + "\n")
    (root / "properties.yaml").write_text(PROPERTIES)
    (root / "tools.yaml").write_text(TOOLS)
    return root


def _lint(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    *args: str,
) -> tuple[int, str, str]:
    monkeypatch.chdir(root)
    code = main(["lint", *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _json(
    root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, *args: str
) -> tuple[int, dict[str, object]]:
    code, out, _ = _lint(root, capsys, monkeypatch, "--format", "json", *args)
    return code, json.loads(out)


def _diagnostics(report: dict[str, object]) -> list[dict[str, object]]:
    found = report["diagnostics"]
    assert isinstance(found, list)
    return found


def _codes(report: dict[str, object]) -> list[str]:
    return [str(item["code"]) for item in _diagnostics(report)]


class TestTheStarters:
    @pytest.mark.parametrize("example", sorted(STARTERS))
    def test_each_starter_workspace_lints_clean(
        self,
        example: str,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.chdir(tmp_path)
        assert main(["init", example]) == 0
        capsys.readouterr()
        code, report = _json(tmp_path, capsys, monkeypatch)
        assert (code, _codes(report)) == (0, [])

    def test_fast_lint_never_imports_z3(self, tmp_path: Path) -> None:
        _workspace(tmp_path, typo=TYPO)
        script = (
            "import sys\n"
            "from agent_greenflag.cli import main\n"
            "code = main(['lint'])\n"
            "assert 'z3' not in sys.modules, 'fast lint imported z3'\n"
            "sys.exit(code)\n"
        )
        done = _python(script, tmp_path)
        assert done.returncode == 1, done.stderr
        assert "GF122" in done.stdout

    def test_fast_lint_works_when_the_solver_cannot_be_imported(self, tmp_path: Path) -> None:
        _workspace(tmp_path)
        script = (
            "import sys\n"
            "sys.modules['z3'] = None  # any import of z3 now fails\n"
            "from agent_greenflag.cli import main\n"
            "sys.exit(main(['lint']))\n"
        )
        done = _python(script, tmp_path)
        assert done.returncode == 0, done.stdout + done.stderr


def _python(script: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )


class TestTheTypoFixture:
    def test_it_names_the_reference_file_line_and_tool_and_exits_one(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        code, report = _json(_workspace(tmp_path, typo=TYPO), capsys, monkeypatch)
        assert code == 1
        (found,) = _diagnostics(report)
        assert found["code"] == "GF122"
        assert found["severity"] == "error"
        assert (found["path"], found["line"]) == ("rules/typo.dw", 1)
        assert (found["rule_id"], found["tool"]) == ("typo", "refund")
        assert "call.amunt" in str(found["message"])
        assert found["fix"] == "did you mean call.amount?"

    def test_the_human_output_gives_the_location_and_the_fix(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, out, _ = _lint(_workspace(tmp_path, typo=TYPO), capsys, monkeypatch)
        assert out.splitlines()[:2] == [
            "rules/typo.dw:1: error GF122 rule 'typo': call.amunt names argument 'amunt', which "
            "tool 'refund' does not declare",
            "  fix: did you mean call.amount?",
        ]

    def test_no_suggestion_when_no_name_is_close(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rule = "forbid typo on refund when call.zzz > 200"
        _, report = _json(_workspace(tmp_path, typo=rule), capsys, monkeypatch)
        (found,) = _diagnostics(report)
        assert str(found["fix"]).startswith("declare 'zzz' under args of 'refund'")


class TestFindings:
    def _codes_for(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
        rules: str,
    ) -> list[str]:
        _, report = _json(_workspace(tmp_path, extra=rules), capsys, monkeypatch)
        return _codes(report)

    def test_duplicate_ids_across_files_ignore_case(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rule = "forbid Refund-Session-Cap on refund when call.amount > 999"
        code, report = _json(_workspace(tmp_path, extra=rule), capsys, monkeypatch)
        (found,) = _diagnostics(report)
        assert (code, found["code"], found["path"]) == (1, "GF104", "rules/refunds.dw")
        assert found["related"] == [
            {"path": "rules/extra.dw", "line": 1, "rule_id": "Refund-Session-Cap"}
        ]

    def test_an_argument_written_as_a_result_field(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rule = "forbid r on refund when seen terms_response where result.order == call.order"
        rule += " and seen refund where result.amount > 1"
        _, report = _json(_workspace(tmp_path, extra=rule), capsys, monkeypatch)
        (found,) = _diagnostics(report)
        assert found["code"] == "GF123"
        assert found["fix"] == "'amount' is an argument of 'refund': write arg.amount"

    def test_a_result_field_written_as_an_argument(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rule = "forbid r on refund when seen terms_response where arg.accepted == true"
        _, report = _json(_workspace(tmp_path, extra=rule), capsys, monkeypatch)
        (found,) = _diagnostics(report)
        assert found["code"] == "GF123"
        assert found["fix"] == "'accepted' is a result field of 'terms_response': write " + (
            "result.accepted"
        )

    def test_an_unknown_tool_with_a_close_name(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rule = "forbid r on refnd when call.amount > 1"
        _, report = _json(_workspace(tmp_path, extra=rule), capsys, monkeypatch)
        (found,) = _diagnostics(report)
        assert (found["code"], found["fix"]) == ("GF121", "did you mean refund?")

    def test_incompatible_comparison_types(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rule = 'forbid r on refund when call.amount == "lots"'
        assert self._codes_for(tmp_path, capsys, monkeypatch, rule) == ["GF124"]

    def test_a_sum_over_a_string(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rule = "forbid r on refund when sum refund.order > 3"
        assert self._codes_for(tmp_path, capsys, monkeypatch, rule) == ["GF125"]

    def test_repeated_conditions_and_where_tests(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rule = (
            "forbid r on refund when call.amount > 1 and call.amount > 1 and seen terms_response "
            "where result.accepted == true and result.accepted == true"
        )
        code, report = _json(_workspace(tmp_path, extra=rule), capsys, monkeypatch)
        assert (code, _codes(report)) == (0, ["GF201", "GF201"])
        messages = sorted(str(item["message"]) for item in _diagnostics(report))
        assert messages[0] == "condition `call.amount > 1` appears twice"
        assert messages[1].startswith("where test `result.accepted == true` appears twice")

    def test_the_same_restriction_under_two_ids(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rule = "forbid other-positive on refund when call.amount <= 0"
        _, report = _json(_workspace(tmp_path, extra=rule), capsys, monkeypatch)
        (found,) = _diagnostics(report)
        assert (found["code"], found["rule_id"]) == ("GF202", "refund-amount-positive")
        assert found["related"] == [
            {"path": "rules/extra.dw", "line": 1, "rule_id": "other-positive"}
        ]

    def test_conditions_in_another_order_are_the_same_restriction(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rules = "\n".join(
            (
                'forbid a on refund when call.amount > 5 and call.order == "x"',
                'forbid b on refund when call.order == "x" and call.amount > 5',
            )
        )
        assert self._codes_for(tmp_path, capsys, monkeypatch, rules) == ["GF202"]

    def test_an_inactive_permit_rule(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rule = "permit small on refund when call.amount < 20"
        assert self._codes_for(tmp_path, capsys, monkeypatch, rule) == ["GF203"]

    def test_an_unrestricted_tool_is_not_a_finding(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # terms_response has no rule on it at all; that alone says nothing about a mistake.
        assert self._codes_for(tmp_path, capsys, monkeypatch, "# nothing here") == []

    def test_a_property_naming_an_unknown_field(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _workspace(tmp_path)
        bad = PROPERTIES.replace(
            "sum refund.amount + call.amount", "sum refund.amout + call.amount"
        )
        (tmp_path / "properties.yaml").write_text(bad)
        code, report = _json(tmp_path, capsys, monkeypatch)
        (found,) = _diagnostics(report)
        assert code == 1
        assert (found["code"], found["path"]) == ("GF122", "properties.yaml")
        assert found["property_id"] == "refunds-capped-per-session"
        assert found["fix"] == "did you mean refund.amount?"


class TestPromotedWarningsUnsupportedConstructs:
    RULES = 'forbid r on refund when call.order matches "[ab]*"'

    def test_a_construct_the_prover_refuses_is_a_warning(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        code, report = _json(_workspace(tmp_path, extra=self.RULES), capsys, monkeypatch)
        assert (code, _codes(report)) == (0, ["GF204"])

    def test_warnings_alone_exit_zero_unless_promoted(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _workspace(tmp_path, extra=self.RULES)
        assert _lint(root, capsys, monkeypatch)[0] == 0
        assert _lint(root, capsys, monkeypatch, "--warnings-as-errors")[0] == 1

    @pytest.mark.parametrize(
        "condition",
        [
            'call.order matches "[ab]*"',
            'call.order matches "a\\\\*"',
            'call.order == "a\\\\b"',
            'call.order == "\U000e0041"',
            "sum refund.amount > 3",
        ],
    )
    def test_every_warned_construct_is_one_the_solver_refuses(
        self, condition: str, tmp_path: Path
    ) -> None:
        tools_text = TOOLS.replace("amount: integer", "amount: number")
        (tmp_path / "tools.yaml").write_text(tools_text)
        tools = load_tools(tmp_path / "tools.yaml")
        (rule,) = parse_rules(f"forbid r on refund when {condition}")
        result = lint.Report()
        lint._rule_warnings(lint.PlacedRule(tmp_path / "x.dw", rule), tools, result)
        assert [item.code for item in result.diagnostics] == ["GF204"]
        prop = Property("p", "p", rule.tool, rule.conditions, 1)
        outcome = find_violation((), tools, prop, depth=2, timeout_s=30)
        assert isinstance(outcome, Unknown)


class TestReporting:
    def test_two_broken_files_both_appear_in_one_run(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _workspace(tmp_path, a="forbid x on refund when call.nope > 1", b="forbid y on")
        code, report = _json(root, capsys, monkeypatch)
        places = [(item["path"], item["code"]) for item in _diagnostics(report)]
        assert (code, places) == (1, [("rules/a.dw", "GF122"), ("rules/b.dw", "GF101")])

    def test_every_misfit_in_one_rule_is_reported(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rule = "forbid r on refund when call.amnt > 1 and seen nowhere and call.ordr == call.x"
        _, report = _json(_workspace(tmp_path, extra=rule), capsys, monkeypatch)
        messages = [str(item["message"]) for item in _diagnostics(report)]
        assert _codes(report) == ["GF121", "GF122", "GF122"]
        assert not any("call.x" in message for message in messages)

    def test_a_line_that_does_not_parse_does_not_cascade(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rules = "\n".join(
            (
                "forbid broken on refnd when call.amunt >",
                "forbid fine on refnd when call.amount > 5",
                "forbid also-broken on refund when call.amount ~ 5",
            )
        )
        _, report = _json(_workspace(tmp_path, extra=rules), capsys, monkeypatch)
        found = [(item["line"], item["code"]) for item in _diagnostics(report)]
        assert found == [(1, "GF101"), (2, "GF121"), (3, "GF101")]

    def test_a_bad_version_line_stops_that_file_and_says_so(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rules = "version 3\nforbid a on refund when call.amount > 5 within 1h"
        code, report = _json(_workspace(tmp_path, extra=rules), capsys, monkeypatch)
        assert (code, _codes(report)) == (1, ["GF101"])
        skipped = report["skipped"]
        assert isinstance(skipped, list)
        assert skipped[0]["check"] == "rules"
        assert skipped[0]["path"] == "rules/extra.dw"

    def test_an_unreadable_rule_file(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _workspace(tmp_path)
        (root / "rules" / "bad.dw").write_bytes(b'forbid a on refund when call.order == "\xff"\n')
        code, report = _json(root, capsys, monkeypatch)
        assert (code, _codes(report)) == (1, ["GF102"])

    def test_a_broken_model_is_located_and_skips_the_reference_checks(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _workspace(tmp_path, typo=TYPO)
        (root / "tools.yaml").write_text(TOOLS.replace("amount: integer", "amount: money"))
        code, report = _json(root, capsys, monkeypatch)
        (found,) = _diagnostics(report)
        assert (code, found["code"], found["path"]) == (1, "GF111", "tools.yaml")
        assert isinstance(found["line"], int)
        skipped = report["skipped"]
        assert isinstance(skipped, list)
        assert [entry["check"] for entry in skipped] == ["references"]

    def test_json_is_deterministic_and_versioned(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _workspace(tmp_path, a=TYPO, b="permit p on refund", c="forbid y on")
        (root / "properties.yaml").unlink()
        first = _lint(root, capsys, monkeypatch, "--format", "json")[1]
        second = _lint(root, capsys, monkeypatch, "--format", "json")[1]
        assert first == second
        report = json.loads(first)
        assert report["schema_version"] == 1
        assert report["summary"] == {"errors": 2, "warnings": 1, "info": 0, "exit_code": 1}
        assert report["skipped"][0]["check"] == "properties"
        keys = [(d["path"], d["line"] or 0, d["code"]) for d in report["diagnostics"]]
        assert keys == sorted(keys)

    def test_human_and_json_report_the_same_findings(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _workspace(tmp_path, a=TYPO, b="permit p on refund")
        _, report = _json(root, capsys, monkeypatch)
        _, out, _ = _lint(root, capsys, monkeypatch)
        human = [line.split()[2] for line in out.splitlines() if " GF" in line]
        assert human == _codes(report)

    def test_lint_never_rewrites_its_inputs(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _workspace(tmp_path, typo=TYPO)
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in _files(root)}
        _lint(root, capsys, monkeypatch, "--warnings-as-errors")
        after = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in _files(root)}
        assert after == before


def _files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*") if path.is_file())


class TestConfiguration:
    @pytest.mark.parametrize("option", ["--tools", "--properties", "--rules"])
    def test_a_missing_explicit_input_exits_two(
        self,
        option: str,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        code, _, err = _lint(_workspace(tmp_path), capsys, monkeypatch, option, "nowhere.yaml")
        assert code == 2
        assert "nowhere.yaml not found" in err

    def test_a_missing_default_model_skips_only_its_checks(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _workspace(tmp_path, typo=TYPO, p="permit p on refund")
        (root / "tools.yaml").unlink()
        code, report = _json(root, capsys, monkeypatch)
        assert (code, _codes(report)) == (0, ["GF203"])
        skipped = report["skipped"]
        assert isinstance(skipped, list)
        assert [entry["check"] for entry in skipped] == ["references"]

    def test_findings_are_kept_when_a_configuration_error_wins(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _workspace(tmp_path, typo=TYPO)
        code, report = _json(root, capsys, monkeypatch, "--properties", "missing.yaml")
        assert (code, _codes(report)) == (2, ["GF122"])
        assert report["configuration_errors"] == ["missing.yaml not found. Pass --properties FILE."]

    def test_depth_without_deep_exits_two(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert _lint(_workspace(tmp_path), capsys, monkeypatch, "--depth", "3")[0] == 2

    def test_an_unknown_option_exits_two(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        code, _, err = _lint(_workspace(tmp_path), capsys, monkeypatch, "--fix")
        assert code == 2
        assert err.startswith("greenflag lint: ")


class TestScanRules:
    def test_it_yields_every_line_and_parse_rules_raises_the_first_error(self) -> None:
        text = "forbid a on t\nforbid b on\nforbid c on t when\nforbid d on t"
        items = list(scan_rules(text, "f"))
        assert [type(item).__name__ for item in items] == [
            "Rule",
            "RuleSyntaxError",
            "RuleSyntaxError",
            "Rule",
        ]
        with pytest.raises(RuleSyntaxError) as err:
            parse_rules(text, "f")
        assert err.value.line == 2


DEEP_TIMEOUT = "30"


class TestDeep:
    def _deep(
        self,
        root: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
        *args: str,
    ) -> tuple[int, dict[str, object]]:
        return _json(
            root, capsys, monkeypatch, "--deep", "--depth", "3", "--timeout", DEEP_TIMEOUT, *args
        )

    def test_the_starter_rules_each_change_a_decision(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        code, report = self._deep(_workspace(tmp_path), capsys, monkeypatch)
        assert (code, _codes(report)) == (0, [])
        deep = report["deep"]
        assert isinstance(deep, dict)
        assert deep["depth"] == 3
        assert any("at most 3 calls" in note for note in deep["assumptions"])

    def test_a_redundant_restriction(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rule = "forbid big on refund when call.amount > 300"
        code, report = self._deep(_workspace(tmp_path, extra=rule), capsys, monkeypatch)
        (found,) = _diagnostics(report)
        assert (code, found["code"], found["rule_id"]) == (0, "GF301", "big")
        assert "within depth 3" in str(found["message"])

    def test_an_unreachable_target_is_told_apart_from_redundancy(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rules = 'forbid off on terms_response\nforbid odd on terms_response when call.order == "x"'
        code, report = self._deep(_workspace(tmp_path, extra=rules), capsys, monkeypatch)
        found = {(item["code"], item["tool"], item["rule_id"]) for item in _diagnostics(report)}
        assert code == 0
        # off denies every terms_response, so odd can never fire: GF302, not redundancy. off
        # itself changes decisions, so it is not reported. Refunds need accepted terms, so the
        # other refund rules can never fire either; refund-needs-terms does change decisions.
        assert found == {
            ("GF303", "terms_response", None),
            ("GF302", "terms_response", "odd"),
            ("GF303", "refund", None),
            ("GF302", "refund", "refund-session-cap"),
            ("GF302", "refund", "refund-amount-positive"),
        }

    def test_a_rule_whose_removal_changes_a_decision_is_not_reported(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Each rule denies some call the other allows: refund 160 alone, or 150 then 150.
        rule = "forbid big on refund when call.amount > 150"
        code, report = self._deep(_workspace(tmp_path, extra=rule), capsys, monkeypatch)
        assert (code, _codes(report)) == (0, [])

    def test_a_finding_is_bounded_by_the_depth(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # With refunds of at most 100, a session of terms and two refunds cannot pass 200, so
        # within depth 3 the session cap denies nothing more. A fourth call changes that.
        root = _workspace(tmp_path, extra="forbid big on refund when call.amount > 100")
        _, shallow = self._deep(root, capsys, monkeypatch)
        assert [(d["code"], d["rule_id"]) for d in _diagnostics(shallow)] == [
            ("GF301", "refund-session-cap")
        ]
        deeper = _json(root, capsys, monkeypatch, "--deep", "--depth", "4")[1]
        assert _codes(deeper) == []

    def test_a_timeout_exits_two_and_claims_nothing(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        rule = "forbid big on refund when call.amount > 300"

        def times_out(*_args: object, **_kwargs: object) -> Unknown:
            return Unknown("timeout")

        def comparison_times_out(*_args: object, depth: int, timeout_s: float) -> object:
            results = [
                policydiff.DirectionResult(direction, policydiff.SearchStatus.UNKNOWN, 0, "timeout")
                for direction in policydiff.DIRECTIONS
            ]
            return policydiff.PolicyComparison(depth, timeout_s, results[0], results[1], 0.0)

        monkeypatch.setattr(lint_deep, "compare_policies", comparison_times_out)
        monkeypatch.setattr(lint_deep, "reachable", times_out)
        code, report = self._deep(_workspace(tmp_path, extra=rule), capsys, monkeypatch)
        assert (code, _codes(report)) == (2, [])
        skipped = report["skipped"]
        assert isinstance(skipped, list)
        assert {entry["check"] for entry in skipped} == {"deep.reachability", "deep.redundancy"}
        assert all(entry["incomplete"] for entry in skipped)

    def test_a_question_the_solver_refuses_exits_two(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rule = 'forbid odd on refund when call.order matches "[ab]*"'
        code, report = self._deep(_workspace(tmp_path, extra=rule), capsys, monkeypatch)
        assert code == 2
        assert _codes(report) == ["GF204"]

    def test_rule_errors_stop_the_deep_questions_but_keep_the_findings(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        code, report = self._deep(_workspace(tmp_path, typo=TYPO), capsys, monkeypatch)
        assert (code, _codes(report)) == (2, ["GF122"])
        assert report["deep"] is None

    def test_deep_needs_the_model(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _workspace(tmp_path)
        (root / "tools.yaml").unlink()
        code, report = self._deep(root, capsys, monkeypatch)
        assert code == 2
        assert report["configuration_errors"] == ["tools.yaml not found. Pass --tools FILE."]
