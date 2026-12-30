"""`greenflag test`: declarative policy scenarios run through the real engine (issue 29)."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import cast

import pytest

from agent_greenflag.cli import main
from agent_greenflag.engine import RuleEngine
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.policy_tests import command
from agent_greenflag.policy_tests.runner import run_case, run_suite
from agent_greenflag.policy_tests.suite import SuiteError, load_suite

REFUND_RULES = (
    "forbid refund-needs-terms on refund when unseen terms_response "
    "where result.order == call.order and result.accepted == true\n"
)
DEPLOY_RULES = (
    'forbid a-prod-guard on deploy when call.env == "prod"\n'
    'forbid b-prod-freeze on deploy when call.env == "prod"\n'
    'forbid c-dev-guard on deploy when call.env == "dev"\n'
)
WINDOW_RULES = "version 2\nforbid deploy-cooldown on deploy when seen deploy within 60s\n"
PROPOSAL_RULES = (
    "forbid propose-needs-read on propose when unseen read where arg.resource == call.resource\n"
)


def _write(folder: Path, name: str, text: str) -> Path:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _run(args: Sequence[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    code = main(["test", *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _json(args: Sequence[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, object]]:
    code, out, _ = _run([*args, "--format", "json"], capsys)
    document = json.loads(out)
    assert isinstance(document, dict)
    return code, document


def _results(document: dict[str, object]) -> list[dict[str, object]]:
    results = document["results"]
    assert isinstance(results, list)
    return results


def _project(tmp_path: Path, rules: str, suite: str) -> tuple[Path, Path]:
    rules_file = _write(tmp_path, "rules/policy.dw", rules)
    suite_file = _write(tmp_path, "policy-tests/suite.yaml", suite)
    return rules_file, suite_file


class TestRefundStarter:
    """Acceptance: the refund starter's two sample cases pass; a wrong order fails case two."""

    def test_both_sample_cases_pass(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        assert main(["init", "refunds"]) == 0
        capsys.readouterr()
        code, out, _ = _run([], capsys)
        assert code == 0
        assert "2 tests: 2 passed, 0 failed, 0 errors" in out

    def test_another_order_fails_the_second_case_and_names_the_rule(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        assert main(["init", "refunds"]) == 0
        suite = tmp_path / "policy-tests" / "refunds.yaml"
        text = suite.read_text()
        suite.write_text(text.replace('result: {order: "1042"', 'result: {order: "1043"'))
        capsys.readouterr()
        code, out, _ = _run(["policy-tests/refunds.yaml", "--rules", "rules/"], capsys)
        assert code == 1
        assert "PASS policy-tests/refunds.yaml: Refund without terms" in out
        assert "FAIL policy-tests/refunds.yaml: Refund with matching acceptance" in out
        assert "expected allow, got deny by refund-needs-terms" in out


class TestRuleAssertions:
    SUITE = """\
schema_version: 1
tests:
  - name: matching id among several firing rules
    call: {tool: deploy, args: {env: prod}}
    expect: {decision: deny, rule: b-prod-freeze}
  - name: wrong id with the right decision
    call: {tool: deploy, args: {env: prod}}
    expect: {decision: deny, rule: c-dev-guard}
  - name: plain allow
    call: {tool: deploy, args: {env: test}}
    expect: {decision: allow}
"""

    def test_wrong_rule_fails_even_on_deny_and_a_member_passes(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rules, suite = _project(tmp_path, DEPLOY_RULES, self.SUITE)
        code, document = _json([str(suite), "--rules", str(rules)], capsys)
        assert code == 1
        statuses = [result["status"] for result in _results(document)]
        assert statuses == ["pass", "fail", "pass"]
        wrong = _results(document)[1]
        assert wrong["actual"] == {
            "decision": "deny",
            "rule_ids": ["a-prod-guard", "b-prod-freeze"],
            "reason": "denied by rule a-prod-guard, b-prod-freeze",
        }
        assert wrong["message"] == (
            "expected c-dev-guard among the firing rules, got a-prod-guard, b-prod-freeze"
        )

    def test_an_unknown_expected_rule_is_invalid_input(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rules, suite = _project(
            tmp_path,
            DEPLOY_RULES,
            "schema_version: 1\ntests:\n  - name: typo\n    call: {tool: deploy}\n"
            "    expect: {decision: deny, rule: a-prod-gaurd}\n",
        )
        code, out, err = _run([str(suite), "--rules", str(rules)], capsys)
        assert code == 2
        assert out == ""
        assert "scenario 'typo': expect.rule 'a-prod-gaurd' is not a loaded rule" in err


class TestSetupSteps:
    def test_a_denied_setup_step_fails_and_never_counts_as_the_expected_denial(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        suite_text = """\
schema_version: 1
tests:
  - name: denied setup
    history:
      - {tool: refund, args: {order: A, amount: 5}}
    call: {tool: refund, args: {order: A, amount: 5}}
    expect: {decision: deny, rule: refund-needs-terms}
"""
        rules, suite = _project(tmp_path, REFUND_RULES, suite_text)
        code, document = _json([str(suite), "--rules", str(rules)], capsys)
        assert code == 1
        (result,) = _results(document)
        assert result["status"] == "fail"
        assert result["actual"] is None
        setup = result["setup_step"]
        assert isinstance(setup, dict)
        assert setup["index"] == 0
        assert setup["line"] == 5
        assert setup["tool"] == "refund"
        assert isinstance(setup["verdict"], dict)
        assert setup["verdict"]["rule_ids"] == ["refund-needs-terms"]
        assert "history[0]" in str(result["message"])

    def test_a_result_counts_once_its_step_is_allowed(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        suite_text = """\
schema_version: 1
tests:
  - name: accepted
    history:
      - {tool: terms_response, args: {order: A}, result: {order: A, accepted: true}}
    call: {tool: refund, args: {order: A}}
    expect: {decision: allow}
  - name: no result
    history:
      - {tool: terms_response, args: {order: A}}
    call: {tool: refund, args: {order: A}}
    expect: {decision: deny, rule: refund-needs-terms}
"""
        rules, suite = _project(tmp_path, REFUND_RULES, suite_text)
        code, _, _ = _run([str(suite), "--rules", str(rules)], capsys)
        assert code == 0

    def test_each_scenario_starts_from_an_empty_history(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        suite_text = """\
schema_version: 1
tests:
  - name: first has terms
    history:
      - {tool: terms_response, args: {order: A}, result: {order: A, accepted: true}}
    call: {tool: refund, args: {order: A}}
    expect: {decision: allow}
  - name: second does not inherit them
    call: {tool: refund, args: {order: A}}
    expect: {decision: deny}
"""
        rules, suite = _project(tmp_path, REFUND_RULES, suite_text)
        code, _, _ = _run([str(suite), "--rules", str(rules)], capsys)
        assert code == 0


class _RaisingEngine:
    def evaluate(self, history: Sequence[Event], call: Call, *, now: str | None = None) -> Verdict:
        raise RuntimeError("boom")


class _SilentDenyEngine:
    def evaluate(self, history: Sequence[Event], call: Call, *, now: str | None = None) -> Verdict:
        return Verdict(allowed=False, rule_ids=(), reason="denied")


class _NotAVerdictEngine:
    def evaluate(self, history: Sequence[Event], call: Call, *, now: str | None = None) -> object:
        return "deny"


DENY_SUITE = """\
schema_version: 1
tests:
  - name: expects a denial
    call: {tool: refund, args: {order: A}}
    expect: {decision: deny}
  - name: expects a denial after setup
    history:
      - {tool: terms_response, args: {order: A}}
    call: {tool: refund, args: {order: A}}
    expect: {decision: deny}
"""


class TestEngineErrors:
    @pytest.mark.parametrize(
        "engine",
        [_RaisingEngine(), _SilentDenyEngine(), cast(RuleEngine, _NotAVerdictEngine())],
        ids=["raises", "denies-without-a-rule", "returns-text"],
    )
    def test_an_engine_failure_never_passes_an_expected_denial(
        self, tmp_path: Path, engine: RuleEngine
    ) -> None:
        suite = load_suite(_write(tmp_path, "suite.yaml", DENY_SUITE))
        results = run_suite(engine, suite)
        assert [result.status for result in results] == ["error", "error"]
        assert results[1].setup is not None
        assert results[1].setup.index == 0

    def test_through_the_command_an_engine_error_exits_two_and_keeps_going(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        rules, suite = _project(tmp_path, REFUND_RULES, DENY_SUITE)
        monkeypatch.setattr(command, "BuiltinEngine", lambda rules: _RaisingEngine())
        code, document = _json([str(suite), "--rules", str(rules)], capsys)
        assert code == 2
        assert document["outcome"] == "error"
        assert [result["status"] for result in _results(document)] == ["error", "error"]
        assert _results(document)[0]["message"] == "target call: engine error: RuntimeError"
        assert document["totals"] == {"cases": 2, "passed": 0, "failed": 0, "errors": 2}


VALID_CASE = (
    "  - name: ok\n    call: {tool: refund, args: {order: A}}\n    expect: {decision: deny}\n"
)
HEAD = "schema_version: 1\ntests:\n"


class TestValidation:
    """Malformed suites stop the run before any scenario runs, with file, line and scenario."""

    @pytest.mark.parametrize(
        ("body", "message"),
        [
            (
                HEAD + VALID_CASE.replace("    expect", "    expected: 1\n    expect"),
                "suite.yaml:5: scenario 'ok': unknown key 'expected' in a test",
            ),
            (
                HEAD + VALID_CASE + "    name: again\n",
                "suite.yaml:6: scenario 'ok': duplicate key 'name' in a test",
            ),
            (
                HEAD + "  - name: dup\n    call: {tool: refund, args: {order: A, order: B}}\n"
                "    expect: {decision: deny}\n",
                "suite.yaml:4: scenario 'dup': duplicate key 'order'",
            ),
            (HEAD + VALID_CASE + VALID_CASE, "suite.yaml:6: duplicate scenario name 'ok'"),
            (
                HEAD + VALID_CASE.replace("decision: deny", "decision: block"),
                "suite.yaml:5: scenario 'ok': expect.decision must be allow or deny",
            ),
            (
                HEAD + VALID_CASE.replace("decision: deny", "decision: allow, rule: x"),
                "suite.yaml:5: scenario 'ok': expect.rule names a denying rule, so it needs deny",
            ),
            (
                HEAD + VALID_CASE.replace("args: {order: A}", "args: [A]"),
                "suite.yaml:4: scenario 'ok': call.args must be a mapping",
            ),
            (
                HEAD + VALID_CASE.replace("tool: refund, ", ""),
                "suite.yaml:4: scenario 'ok': call needs a tool",
            ),
            (
                HEAD + VALID_CASE.replace("tool: refund", 'tool: ""'),
                "suite.yaml:4: scenario 'ok': call.tool must not be empty",
            ),
            (
                HEAD + VALID_CASE.replace("tool: refund", "tool: 7"),
                "suite.yaml:4: scenario 'ok': call.tool must be a string",
            ),
            (
                HEAD + "  - call: {tool: refund}\n    expect: {decision: deny}\n",
                "a test needs a name",
            ),
            (HEAD + "  - name: no call\n    expect: {decision: deny}\n", "missing call"),
            (HEAD + "  - name: no expect\n    call: {tool: refund}\n", "missing expect"),
            (
                HEAD
                + VALID_CASE.replace(
                    "args: {order: A}", "args: {order: A}, at: 2026-12-01T10:00:00"
                ),
                "call.at must be an ISO 8601 time with a zone",
            ),
            ("schema_version: 2\ntests:\n" + VALID_CASE, "schema_version must be the integer 1"),
            ("tests:\n" + VALID_CASE, "missing schema_version"),
            ("schema_version: 1\ntests: []\n", "tests is empty"),
            ("schema_version: 1\n", "missing tests"),
            ("", "suite.yaml:1: empty file"),
            ("schema_version: 1\ntests: [\n", "invalid YAML"),
            (
                HEAD + VALID_CASE.replace("args: {order: A}", "args: {order: !!binary aGk=}"),
                "unsupported value tag",
            ),
            (
                "base: &b {decision: deny}\n" + HEAD + "  - name: m\n    call: {tool: refund}\n"
                "    expect: {<<: *b}\n",
                "unknown key 'base' in the suite",
            ),
        ],
    )
    def test_a_malformed_suite_exits_two_and_runs_nothing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], body: str, message: str
    ) -> None:
        rules, suite = _project(tmp_path, REFUND_RULES, body)
        code, out, err = _run([str(suite), "--rules", str(rules)], capsys)
        assert code == 2
        assert out == ""
        assert message in err

    def test_merge_keys_are_refused(self, tmp_path: Path) -> None:
        body = HEAD + "  - name: m\n    call: {tool: refund}\n    expect: {<<: {decision: deny}}\n"
        with pytest.raises(SuiteError, match="merge keys"):
            load_suite(_write(tmp_path, "suite.yaml", body))

    def test_a_bad_file_stops_the_run_even_when_another_is_good(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rules, _ = _project(tmp_path, REFUND_RULES, HEAD + VALID_CASE)
        _write(tmp_path, "policy-tests/z.yaml", HEAD + VALID_CASE.replace("deny", "nope"))
        code, document = _json([str(tmp_path / "policy-tests"), "--rules", str(rules)], capsys)
        assert code == 2
        assert document["outcome"] == "invalid"
        assert document["results"] == []
        errors = document["errors"]
        assert isinstance(errors, list)
        assert len(errors) == 1
        assert "z.yaml:5: scenario 'ok'" in errors[0]

    def test_rules_that_cannot_load_exit_two(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _, suite = _project(tmp_path, REFUND_RULES, HEAD + VALID_CASE)
        code, _, err = _run([str(suite), "--rules", str(tmp_path / "missing")], capsys)
        assert code == 2
        assert "cannot load rules" in err

    def test_an_unknown_format_exits_two(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        code, _, err = _run(["--format", "xml"], capsys)
        assert code == 2
        assert err.startswith("greenflag test: ")


class TestTimes:
    """Window tests: inclusive boundary, one second outside, explicit times, no wall clock."""

    SUITE = """\
schema_version: 1
tests:
  - name: at the boundary
    history:
      - {tool: deploy, at: "2026-12-01T10:00:00Z"}
    call: {tool: deploy, at: "2026-12-01T10:01:00Z"}
    expect: {decision: deny, rule: deploy-cooldown}
  - name: one second outside
    history:
      - {tool: deploy, at: "2026-12-01T10:00:00Z"}
    call: {tool: deploy, at: "2026-12-01T10:01:01Z"}
    expect: {decision: allow}
  - name: same second, declared order
    history:
      - {tool: deploy, at: "2026-12-01T10:00:00+02:00"}
    call: {tool: deploy, at: "2026-12-01T08:00:00Z"}
    expect: {decision: deny}
  - name: unquoted YAML times
    history:
      - {tool: deploy, at: 2026-12-01T10:00:00Z}
    call: {tool: deploy, at: 2026-12-01T10:00:30Z}
    expect: {decision: deny}
"""

    def test_window_boundaries(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        rules, suite = _project(tmp_path, WINDOW_RULES, self.SUITE)
        code, document = _json([str(suite), "--rules", str(rules)], capsys)
        assert code == 0
        assert document["totals"] == {"cases": 4, "passed": 4, "failed": 0, "errors": 0}

    def test_reversed_case_order_gives_the_same_outcomes(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rules, suite = _project(tmp_path, WINDOW_RULES, self.SUITE)
        _, forward = _json([str(suite), "--rules", str(rules)], capsys)
        head, *cases = self.SUITE.split("  - name: ")
        reversed_text = head + "".join("  - name: " + case for case in reversed(cases))
        backward_file = _write(tmp_path, "reversed.yaml", reversed_text)
        _, backward = _json([str(backward_file), "--rules", str(rules)], capsys)

        def outcomes(document: dict[str, object]) -> dict[object, tuple[object, object]]:
            return {r["name"]: (r["status"], r["actual"]) for r in _results(document)}

        assert [r["name"] for r in _results(backward)] == list(reversed(list(outcomes(forward))))
        assert outcomes(backward) == outcomes(forward)

    def test_a_windowed_tool_needs_explicit_times(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        body = HEAD + "  - name: untimed\n    call: {tool: deploy}\n    expect: {decision: allow}\n"
        rules, suite = _project(tmp_path, WINDOW_RULES, body)
        code, _, err = _run([str(suite), "--rules", str(rules)], capsys)
        assert code == 2
        assert "suite.yaml:4: scenario 'untimed': deploy has a rule with a time window" in err

    def test_times_must_not_go_backwards(self, tmp_path: Path) -> None:
        body = (
            HEAD + "  - name: backwards\n    history:\n"
            '      - {tool: deploy, at: "2026-12-01T10:00:01Z"}\n'
            '    call: {tool: deploy, at: "2026-12-01T10:00:00Z"}\n    expect: {decision: allow}\n'
        )
        with pytest.raises(SuiteError, match=r"suite.yaml:6: scenario 'backwards': time goes back"):
            load_suite(_write(tmp_path, "suite.yaml", body))

    def test_some_steps_timed_and_some_not_is_refused(self, tmp_path: Path) -> None:
        body = (
            HEAD + "  - name: mixed\n    history:\n      - {tool: deploy}\n"
            '    call: {tool: deploy, at: "2026-12-01T10:00:00Z"}\n    expect: {decision: allow}\n'
        )
        with pytest.raises(SuiteError, match=r"suite.yaml:5: scenario 'mixed': some steps have"):
            load_suite(_write(tmp_path, "suite.yaml", body))


class TestCollection:
    def test_nothing_collected_exits_two(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rules = _write(tmp_path, "rules/policy.dw", REFUND_RULES)
        _write(tmp_path, "policy-tests/notes.txt", "not a suite")
        code, _, err = _run([str(tmp_path / "policy-tests"), "--rules", str(rules)], capsys)
        assert code == 2
        assert "no tests collected" in err

    def test_a_missing_path_exits_two(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        code, _, err = _run([], capsys)
        assert code == 2
        assert "policy-tests does not exist" in err

    def test_folders_are_searched_recursively_in_path_order(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rules = _write(tmp_path, "rules/policy.dw", REFUND_RULES)
        for name in ("b/z.yml", "a.yaml", "b/a.yaml", "c.txt"):
            _write(tmp_path, f"policy-tests/{name}", HEAD + VALID_CASE.replace("ok", name))
        code, document = _json([str(tmp_path / "policy-tests"), "--rules", str(rules)], capsys)
        assert code == 0
        files = [str(r["file"]).rsplit("policy-tests/", 1)[1] for r in _results(document)]
        assert files == ["a.yaml", "b/a.yaml", "b/z.yml"]

    def test_a_symlinked_suite_is_refused(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rules, suite = _project(tmp_path, REFUND_RULES, HEAD + VALID_CASE)
        (tmp_path / "policy-tests" / "link.yaml").symlink_to(suite)
        code, _, err = _run([str(tmp_path / "policy-tests"), "--rules", str(rules)], capsys)
        assert code == 2
        assert "link.yaml:1: refusing symlink" in err


def _snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        path.relative_to(root).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


class TestRepeatable:
    def test_two_runs_print_the_same_document_and_change_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        assert main(["init", "refunds"]) == 0
        capsys.readouterr()
        before = _snapshot(tmp_path)
        first = _run(["--format", "json"], capsys)
        second = _run(["--format", "json"], capsys)
        assert first == second
        assert first[0] == 0
        assert _snapshot(tmp_path) == before

    def test_later_scenarios_run_after_a_failure(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        body = HEAD + VALID_CASE.replace("deny", "allow") + VALID_CASE.replace("ok", "after")
        rules, suite = _project(tmp_path, REFUND_RULES, body)
        code, out, _ = _run([str(suite), "--rules", str(rules)], capsys)
        assert code == 1
        assert out.splitlines()[0].startswith("FAIL ")
        assert out.splitlines()[3].startswith("PASS ")
        assert out.splitlines()[3].endswith(": after")
        assert out.splitlines()[-1] == "2 tests: 1 passed, 1 failed, 0 errors"


class TestSameResourceReadBeforeProposal:
    """An independent fixture: a proposal needs an earlier read of the same resource."""

    SUITE = """\
schema_version: 1
tests:
  - name: read then propose the same resource
    history:
      - {tool: read, args: {resource: doc-1}, result: {text: draft}}
    call: {tool: propose, args: {resource: doc-1}}
    expect: {decision: allow}
  - name: read another resource then propose
    history:
      - {tool: read, args: {resource: doc-2}, result: {text: other}}
    call: {tool: propose, args: {resource: doc-1}}
    expect: {decision: deny, rule: propose-needs-read}
  - name: propose with no read
    call: {tool: propose, args: {resource: doc-1}}
    expect: {decision: deny, rule: propose-needs-read}
"""

    def test_the_fixture_passes(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        rules, suite = _project(tmp_path, PROPOSAL_RULES, self.SUITE)
        code, out, _ = _run([str(suite), "--rules", str(rules)], capsys)
        assert code == 0, out


def test_running_the_tests_loads_no_solver(tmp_path: Path) -> None:
    rules, suite = _project(tmp_path, REFUND_RULES, HEAD + VALID_CASE)
    code = (
        "import sys; from agent_greenflag.cli import main; "
        f"rc = main(['test', {str(suite)!r}, '--rules', {str(rules)!r}]); "
        "print('z3' in sys.modules, 'agent_greenflag.prove' in sys.modules, rc)"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True, timeout=60
    )
    assert result.stdout.strip().splitlines()[-1] == "False False 0"


def test_run_case_uses_only_the_scenario_times(tmp_path: Path) -> None:
    suite = load_suite(_write(tmp_path, "s.yaml", TestTimes.SUITE))
    seen: list[str | None] = []

    class Recorder:
        def evaluate(
            self, history: Sequence[Event], call: Call, *, now: str | None = None
        ) -> Verdict:
            seen.append(now)
            return Verdict(allowed=True, rule_ids=(), reason="ok")

    run_case(Recorder(), suite.source, suite.cases[0])
    assert seen == ["2026-12-01T10:00:00Z", "2026-12-01T10:01:00Z"]


class TestInitWritesTheStarterSuite:
    def test_refunds_writes_policy_tests_and_coding_does_not(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        refunds = tmp_path / "refunds"
        coding = tmp_path / "coding"
        refunds.mkdir()
        coding.mkdir()
        monkeypatch.chdir(refunds)
        assert main(["init", "refunds"]) == 0
        assert "policy-tests/refunds.yaml" in capsys.readouterr().out
        assert (refunds / "policy-tests" / "refunds.yaml").is_file()
        monkeypatch.chdir(coding)
        assert main(["init", "coding"]) == 0
        assert not (coding / "policy-tests").exists()

    def test_an_existing_suite_is_never_overwritten(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        _write(tmp_path, "policy-tests/refunds.yaml", "mine")
        assert main(["init", "refunds"]) == 2
        assert "refusing to overwrite existing policy-tests/refunds.yaml" in capsys.readouterr().err
        assert (tmp_path / "policy-tests" / "refunds.yaml").read_text() == "mine"
        assert sorted(p.name for p in tmp_path.iterdir()) == ["policy-tests"]


def test_duplicate_names_across_files_stop_before_execution(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = _write(tmp_path, "rules/policy.dw", REFUND_RULES)
    folder = tmp_path / "policy-tests"
    suite = HEAD + VALID_CASE + VALID_CASE.replace("ok", "second")
    first = _write(folder, "a.yaml", suite)
    other = _write(folder, "nested/copy.yml", "\n" + suite)
    args = ["--rules", str(rules)]
    for path in (first, other):
        assert _run([str(path), *args], capsys)[0] == 0

    def unexpected(*args: object) -> None:
        pytest.fail("invalid collection executed a scenario")

    monkeypatch.setattr(command, "run_suite", unexpected)
    errors = [
        f"{other}:4: duplicate scenario name 'ok' (first at {first}:3)",
        f"{other}:7: duplicate scenario name 'second' (first at {first}:6)",
    ]
    for output in ("json", "text"):
        invocation = [str(folder), *args, "--format", output]
        code, out, err = _run(invocation, capsys)
        assert code == 2
        assert _run(invocation, capsys) == (code, out, err)
        if output == "json":
            assert not err
            assert json.loads(out)["errors"] == errors
            assert json.loads(out)["results"] == []
        else:
            assert not out
            assert err.splitlines() == [f"greenflag test: {error}" for error in errors]
