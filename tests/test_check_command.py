"""T28 (with T32 and T34): `run_check` driven in process on small project folders.

These call agent_greenflag.prove.check.run_check directly (the console script is covered in
tests/test_end_to_end.py). Every run passes
--timeout, so no test waits longer than that for the solver.
"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

import pytest

from agent_greenflag.examples.refunds import PROPERTIES, TOOLS
from agent_greenflag.examples.rules import REFUND_RULES
from agent_greenflag.prove import check, witness

PROP = "refund-only-after-accepted-terms"
TERMS_RULE = "refund-needs-terms"
DEPTH = "3"
SOLVER_TIMEOUT = "30"
NOTE = (
    "note: a proof assumes every call's arguments are present and match their tools.yaml "
    "types; the live gate does not enforce that by default."
)
LIMITS = "proved under the tools.yaml model; unmodeled tools are invisible."


class Run(NamedTuple):
    code: int
    out: str
    err: str

    @property
    def lines(self) -> list[str]:
        return self.out.splitlines()


def _project(root: Path, rules: str = REFUND_RULES) -> Path:
    (root / "rules").mkdir()
    (root / "rules" / "refunds.dw").write_text(rules + "\n")
    (root / "properties.yaml").write_text(PROPERTIES)
    (root / "tools.yaml").write_text(TOOLS)
    return root


def _without_terms_rule() -> str:
    kept = [ln for ln in REFUND_RULES.splitlines() if f"forbid {TERMS_RULE} " not in ln]
    return "\n".join(kept)


def _check(
    root: Path, capsys: pytest.CaptureFixture[str], *args: str, timeout: str = SOLVER_TIMEOUT
) -> Run:
    base = [
        "--rules", str(root / "rules"),
        "--properties", str(root / "properties.yaml"),
        "--tools", str(root / "tools.yaml"),
        "--out", str(root / "found"),
        "--depth", DEPTH,
        "--timeout", timeout,
    ]  # fmt: skip
    code = check.run_check([*base, *args])
    captured = capsys.readouterr()
    return Run(code, captured.out, captured.err)


class TestAProvedProject:
    @pytest.fixture
    def run(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Run:
        return _check(_project(tmp_path), capsys)

    def test_the_exit_code_is_zero(self, run: Run) -> None:
        assert run.code == 0

    def test_the_first_property_has_an_ok_line(self, run: Run) -> None:
        prefix = f"ok   {PROP}: proved to depth 3 (tools.yaml model, "
        assert [ln.endswith(" s)") for ln in run.lines if ln.startswith(prefix)] == [True]

    def test_every_property_is_reported_in_file_order(self, run: Run) -> None:
        ids = [ln.split(":")[0] for ln in run.lines if ln.startswith("ok ")]
        assert ids == [
            f"ok   {PROP}",
            "ok   refunds-capped-per-session",
            "ok   refund-over-20-needs-terms",
            "ok   refunds-never-lower-the-total",
        ]

    def test_the_assumption_note_comes_before_the_limits_line(self, run: Run) -> None:
        assert run.lines[-2:] == [NOTE, LIMITS]

    def test_nothing_is_written_to_stderr(self, run: Run) -> None:
        assert run.err == ""

    def test_no_trace_folder_is_created(self, tmp_path: Path, run: Run) -> None:
        assert not (tmp_path / "found").exists()


class TestAFailingProject:
    @pytest.fixture
    def root(self, tmp_path: Path) -> Path:
        return _project(tmp_path, _without_terms_rule())

    @pytest.fixture
    def run(self, root: Path, capsys: pytest.CaptureFixture[str]) -> Run:
        return _check(root, capsys)

    def test_the_exit_code_is_one(self, run: Run) -> None:
        assert run.code == 1

    def test_the_fail_line_says_the_engine_confirmed_it(self, run: Run) -> None:
        expected = (
            f"FAIL {PROP}: counterexample in 1 call (depth 3, tools.yaml model), "
            "confirmed by the engine"
        )
        assert expected in run.lines

    def test_a_single_call_is_not_pluralised(self, run: Run) -> None:
        assert [ln for ln in run.lines if "in 1 call (" in ln] != []

    def test_the_call_is_listed(self, run: Run) -> None:
        assert [ln for ln in run.lines if ln.startswith("  1. refund ")] != []

    def test_the_trace_line_names_the_file(self, root: Path, run: Run) -> None:
        assert f"  trace: {root / 'found' / (PROP + '.jsonl')}" in run.lines

    def test_the_trace_file_is_readable_by_the_trace_reader(self, root: Path, run: Run) -> None:
        from agent_greenflag.traces import read_events

        assert [e.call.tool for e in read_events(root / "found" / f"{PROP}.jsonl")] == ["refund"]

    def test_the_replay_hint_follows_out_and_rules(self, root: Path, run: Run) -> None:
        hint = f"greenflag replay {root / 'found'}/ --rules {root / 'rules'}/"
        assert f"  replay it: {hint}" in run.lines

    def test_the_other_property_is_still_reported(self, run: Run) -> None:
        assert [ln for ln in run.lines if ln.startswith("ok   refunds-capped-per-session")] != []

    def test_the_last_line_is_the_limits_line(self, run: Run) -> None:
        assert run.lines[-1] == LIMITS


class TestALoosenedRule:
    def test_a_cap_over_the_property_gives_a_counterexample(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        loosened = REFUND_RULES.replace("> 200", "> 250")
        run = _check(_project(tmp_path, loosened), capsys)
        assert [ln for ln in run.lines if ln.startswith("FAIL refunds-capped-per-session")] != []


class TestBadOptions:
    @pytest.mark.parametrize("depth", ["0", "33", "x", "-1"])
    def test_a_depth_outside_one_to_thirty_two_exits_two(
        self, depth: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert _check(_project(tmp_path), capsys, "--depth", depth).code == 2

    def test_the_depth_message_gives_the_range(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert "depth must be 1 to 32" in _check(_project(tmp_path), capsys, "--depth", "33").err

    @pytest.mark.parametrize("seconds", ["0", "-1", "nan", "inf", "x"])
    def test_a_timeout_that_is_not_positive_and_finite_exits_two(
        self, seconds: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert _check(_project(tmp_path), capsys, "--timeout", seconds).code == 2

    def test_a_bad_option_prints_nothing_on_stdout(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert _check(_project(tmp_path), capsys, "--depth", "0").out == ""


HOSTILE_PATHS = {
    "newline": "dir\nFAIL forged",
    "escape": "dir\x1b[2Jx",
    "bidi": "dir\u202eevil",
    "carriage return": "dir\rforged",
}


class TestPathsTheReportCannotShowSafely:
    @pytest.mark.parametrize("option", ["--out", "--rules"])
    @pytest.mark.parametrize("path", HOSTILE_PATHS.values(), ids=HOSTILE_PATHS.keys())
    def test_a_path_with_unsafe_characters_exits_two(
        self, option: str, path: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert _check(_project(tmp_path), capsys, option, path).code == 2

    @pytest.mark.parametrize("option", ["--out", "--rules"])
    @pytest.mark.parametrize("path", HOSTILE_PATHS.values(), ids=HOSTILE_PATHS.keys())
    def test_a_refused_path_prints_nothing_on_stdout(
        self, option: str, path: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert _check(_project(tmp_path), capsys, option, path).out == ""

    @pytest.mark.parametrize("option", ["--out", "--rules"])
    def test_the_refusal_is_one_stderr_line(
        self, option: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        run = _check(_project(tmp_path), capsys, option, "a\nb")
        assert len(run.err.splitlines()) == 1


class TestInputsThatDoNotLoad:
    @pytest.mark.parametrize("name", ["properties.yaml", "tools.yaml"])
    def test_a_missing_file_exits_two(
        self, name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (_project(tmp_path) / name).unlink()
        assert _check(tmp_path, capsys).code == 2

    @pytest.mark.parametrize("name", ["properties.yaml", "tools.yaml"])
    def test_a_missing_file_is_named(
        self, name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (_project(tmp_path) / name).unlink()
        assert name in _check(tmp_path, capsys).err

    def test_a_missing_rules_folder_exits_two(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        run = _check(tmp_path, capsys)
        assert run.code == 2

    def test_a_rule_syntax_error_exits_two(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _project(tmp_path, REFUND_RULES + "\nforbid nonsense\n")
        assert _check(tmp_path, capsys).code == 2

    def test_a_rule_syntax_error_names_the_file_and_line(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _project(tmp_path, REFUND_RULES + "\nforbid nonsense\n")
        assert "refunds.dw:4" in _check(tmp_path, capsys).err

    def test_a_rule_on_an_unmodeled_tool_names_the_file_and_line(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _project(tmp_path, REFUND_RULES + "\nforbid no-wire on wire_transfer\n")
        assert "refunds.dw:4" in _check(tmp_path, capsys).err

    def test_a_rule_on_an_unmodeled_tool_names_the_tool(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _project(tmp_path, REFUND_RULES + "\nforbid no-wire on wire_transfer\n")
        assert "wire_transfer" in _check(tmp_path, capsys).err

    def test_a_version_one_properties_file_exits_two(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (_project(tmp_path) / "properties.yaml").write_text("schema_version: 1\nproperties: []\n")
        assert _check(tmp_path, capsys).code == 2

    def test_a_load_failure_prints_no_report_lines(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (_project(tmp_path) / "tools.yaml").unlink()
        assert _check(tmp_path, capsys).out == ""

    def test_the_defaults_are_the_workspace_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _project(tmp_path)
        monkeypatch.chdir(tmp_path)
        code = check.run_check(["--depth", DEPTH, "--timeout", SOLVER_TIMEOUT])
        capsys.readouterr()
        assert code == 0


class TestUndecidedProperties:
    @pytest.fixture
    def run(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Run:
        rules = REFUND_RULES + '\nforbid odd on refund when call.order matches "a[b]*"\n'
        return _check(_project(tmp_path, rules), capsys)

    def test_an_unencodable_rule_exits_two(self, run: Run) -> None:
        assert run.code == 2

    def test_the_message_names_the_property(self, run: Run) -> None:
        assert PROP in run.err

    def test_no_ok_line_is_printed_for_it(self, run: Run) -> None:
        assert [ln for ln in run.lines if ln.startswith(f"ok   {PROP}")] == []

    def test_a_tiny_timeout_is_not_a_proof(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        tiny = _check(_project(tmp_path), capsys, timeout="0.000001")
        assert tiny.code == 2

    def test_a_tiny_timeout_prints_no_ok_line(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        tiny = _check(_project(tmp_path), capsys, timeout="0.000001")
        assert [ln for ln in tiny.lines if ln.startswith("ok ")] == []


class TestAProverBug:
    @pytest.fixture
    def run(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> Run:
        monkeypatch.setattr(witness, "confirm", lambda rules, prop, events: False)
        return _check(_project(tmp_path, _without_terms_rule()), capsys)

    def test_the_exit_code_is_two(self, run: Run) -> None:
        assert run.code == 2

    def test_the_message_says_prover_bug_and_names_the_property(self, run: Run) -> None:
        message = "prover bug: counterexample not confirmed by the engine"
        assert f"{message} (property {PROP})" in run.err

    def test_no_fail_line_is_printed(self, run: Run) -> None:
        assert [ln for ln in run.lines if ln.startswith("FAIL")] == []

    def test_no_trace_is_written(self, tmp_path: Path, run: Run) -> None:
        assert not (tmp_path / "found").exists()


class TestExitTwoWinsOverOne:
    def test_a_bug_after_a_fail_is_exit_two(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[str] = []

        def confirm_first_only(rules: object, prop: object, events: object) -> bool:
            calls.append("x")
            return len(calls) == 1

        monkeypatch.setattr(witness, "confirm", confirm_first_only)
        rules = _without_terms_rule().replace("> 200", "> 250")
        assert _check(_project(tmp_path, rules), capsys).code == 2


class TestAnUnexpectedError:
    def test_a_crash_in_the_solver_is_exit_two_not_one(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def explode(*args: object, **kwargs: object) -> None:
            raise RecursionError

        monkeypatch.setattr(check, "find_violation", explode)
        assert _check(_project(tmp_path), capsys).code == 2

    def test_the_error_type_is_named_on_stderr(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def explode(*args: object, **kwargs: object) -> None:
            raise RecursionError

        monkeypatch.setattr(check, "find_violation", explode)
        assert "RecursionError" in _check(_project(tmp_path), capsys).err


class TestStaleTraces:
    @pytest.fixture
    def after(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> tuple[Path, Run]:
        root = _project(tmp_path, _without_terms_rule())
        _check(root, capsys)
        (root / "rules" / "refunds.dw").write_text(REFUND_RULES + "\n")
        return root, _check(root, capsys)

    def test_the_run_proves(self, after: tuple[Path, Run]) -> None:
        assert after[1].code == 0

    def test_a_proved_property_removes_its_old_trace(self, after: tuple[Path, Run]) -> None:
        assert not (after[0] / "found" / f"{PROP}.jsonl").exists()


class TestASymlinkedOutFolder:
    @pytest.fixture
    def setup(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> tuple[Path, Run]:
        root = _project(tmp_path)
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (root / "found").symlink_to(elsewhere, target_is_directory=True)
        (root / "rules" / "refunds.dw").write_text(_without_terms_rule() + "\n")
        return elsewhere, _check(root, capsys)

    def test_the_exit_code_is_two(self, setup: tuple[Path, Run]) -> None:
        assert setup[1].code == 2

    def test_nothing_is_written_through_the_link(self, setup: tuple[Path, Run]) -> None:
        assert list(setup[0].iterdir()) == []


class TestProgressOnStderr:
    def test_a_slow_property_reports_its_first_depth_on_stderr(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(check, "PROGRESS_AFTER_SECONDS", 0.0)
        assert "depth 1 of 3..." in _check(_project(tmp_path), capsys).err.splitlines()

    def test_progress_never_reaches_stdout(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(check, "PROGRESS_AFTER_SECONDS", 0.0)
        run = _check(_project(tmp_path), capsys)
        assert [ln for ln in run.lines if ln.startswith("depth ")] == []

    def test_a_fast_property_prints_no_progress(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert "depth" not in _check(_project(tmp_path), capsys).err
