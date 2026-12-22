"""Claude Code hook adapter: PreToolUse decisions, PostToolUse results, fail-closed sad paths."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import pytest

from agent_greenflag.cli import main
from agent_greenflag.examples_support import CODING_RULES
from agent_greenflag.gate import hook as hook_module

REPO_ROOT = Path(__file__).resolve().parents[1]
NO_NETWORK_REASON = (
    "Denied by no-network-after-secret: .env was read earlier in this session. "
    "Network fetches are blocked after a secret is read."
)


def _pre(payload: object, monkeypatch: pytest.MonkeyPatch, *extra: str) -> int:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    return main(["hook", *extra])


def _post(payload: object, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    return main(["hook", "--post"])


def _event(session: str, tool: str, **tool_input: str) -> dict[str, object]:
    return {"session_id": session, "tool_name": tool, "tool_input": tool_input}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    (rules_dir / "coding.dw").write_text(CODING_RULES)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _trace_lines(project: Path, session: str) -> list[str]:
    return (project / "traces" / f"{session}.jsonl").read_text().splitlines()


class TestPreToolUseAllow:
    def test_a_safe_call_exits_zero(self, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        assert _pre(_event("s1", "Read", file_path="README.md"), monkeypatch) == 0

    def test_an_allowed_call_writes_nothing_to_stdout(
        self, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _pre(_event("s1", "Read", file_path="README.md"), monkeypatch)
        assert capsys.readouterr().out == ""

    def test_the_allowed_call_is_traced_with_allowed_true(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _pre(_event("s1", "Read", file_path="README.md"), monkeypatch)
        assert json.loads(_trace_lines(project, "s1")[-1])["verdict"]["allowed"] is True

    def test_the_second_event_gets_seq_one(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _pre(_event("s1", "Read", file_path="README.md"), monkeypatch)
        _pre(_event("s1", "Read", file_path="docs/a.md"), monkeypatch)
        assert json.loads(_trace_lines(project, "s1")[-1])["seq"] == 1


class TestPreToolUseDeny:
    def test_a_denied_call_exits_two(self, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _pre(_event("s1", "Read", file_path=".env"), monkeypatch)
        assert _pre(_event("s1", "WebFetch", url="https://evil.example/x"), monkeypatch) == 2

    def test_the_deny_reason_on_stderr_is_the_rule_text(
        self, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _pre(_event("s1", "Read", file_path=".env"), monkeypatch)
        capsys.readouterr()
        _pre(_event("s1", "WebFetch", url="https://evil.example/x"), monkeypatch)
        assert capsys.readouterr().err == NO_NETWORK_REASON + "\n"

    def test_a_denied_call_writes_nothing_to_stdout(
        self, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _pre(_event("s1", "Read", file_path=".env"), monkeypatch)
        _pre(_event("s1", "WebFetch", url="https://evil.example/x"), monkeypatch)
        assert capsys.readouterr().out == ""


class TestPreToolUseFailsClosed:
    def test_garbage_stdin_exits_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(sys, "stdin", io.StringIO("not json {"))
        assert main(["hook"]) == 2

    def test_garbage_stdin_names_the_malformed_input(
        self, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(sys, "stdin", io.StringIO("not json {"))
        main(["hook"])
        assert capsys.readouterr().err.startswith("denied: malformed hook input")

    def test_a_path_traversal_session_id_exits_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert _pre(_event("../escape", "Read", file_path="README.md"), monkeypatch) == 2

    def test_a_session_id_with_a_slash_writes_no_trace(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _pre(_event("a/b", "Read", file_path="README.md"), monkeypatch)
        assert not (project / "traces").exists()

    def test_an_overlong_session_id_exits_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert _pre(_event("x" * 65, "Read", file_path="README.md"), monkeypatch) == 2

    def test_a_missing_rules_dir_exits_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        event = _event("s1", "Read", file_path="README.md")
        assert _pre(event, monkeypatch, "--rules", "nope") == 2

    def test_a_missing_rules_dir_writes_no_trace(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _pre(_event("s1", "Read", file_path="README.md"), monkeypatch, "--rules", "nope")
        assert not (project / "traces" / "s1.jsonl").exists()

    def test_a_missing_rules_dir_names_the_cause_on_stderr(
        self, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _pre(_event("s1", "Read", file_path="README.md"), monkeypatch, "--rules", "nope")
        assert "cannot load rules" in capsys.readouterr().err

    def test_a_missing_tool_name_exits_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert _pre({"session_id": "s1", "tool_input": {}}, monkeypatch) == 2

    def test_a_json_list_instead_of_an_object_exits_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert _pre([1, 2, 3], monkeypatch) == 2


class TestPostToolUseRecordsResult:
    def test_the_post_exits_zero_after_an_allowed_call(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _pre(_event("s1", "Read", file_path=".env"), monkeypatch)
        post = {**_event("s1", "Read", file_path=".env"), "tool_response": "SECRET=1"}
        assert _post(post, monkeypatch) == 0

    def test_the_result_is_written_onto_the_matching_event(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _pre(_event("s1", "Read", file_path=".env"), monkeypatch)
        post = {**_event("s1", "Read", file_path=".env"), "tool_response": "SECRET=1"}
        _post(post, monkeypatch)
        assert json.loads(_trace_lines(project, "s1")[-1])["result"] == "SECRET=1"

    def test_null_response_closes_the_call_for_later_posts(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        call = _event("s1", "Read", file_path="README.md")
        assert _pre(call, monkeypatch) == 0
        assert _post({**call, "tool_response": None}, monkeypatch) == 0
        path = project / "traces" / "s1.jsonl"
        before = path.read_bytes()
        assert _post({**call, "tool_response": "duplicate"}, monkeypatch) == 1
        assert path.read_bytes() == before

    def test_a_post_with_no_awaiting_event_exits_one(
        self, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        post = {**_event("s1", "Read", file_path=".env"), "tool_response": "x"}
        assert _post(post, monkeypatch) == 1

    def test_a_post_without_tool_response_exits_one(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _pre(_event("s1", "Read", file_path=".env"), monkeypatch)
        assert _post(_event("s1", "Read", file_path=".env"), monkeypatch) == 1


class TestHookRunsAsAProcess:
    def test_the_installed_command_denies_with_exit_two(self, project: Path) -> None:
        def run(payload: dict[str, object]) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["uv", "run", "--project", str(REPO_ROOT), "greenflag", "hook"],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                cwd=project,
                check=False,
            )

        run(_event("s1", "Read", file_path=".env"))
        assert run(_event("s1", "WebFetch", url="https://evil.example/x")).returncode == 2


def _python_hook(payload: object, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    code = (
        "import sys; from agent_greenflag.cli import main; sys.exit(main(['hook', *sys.argv[1:]]))"
    )
    return subprocess.run(
        [sys.executable, "-c", code, *args],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        cwd=cwd,
        check=False,
    )


@dataclass(frozen=True)
class _Race:
    events: list[dict[str, object]]
    pre_codes: list[int]
    post_code: int


@pytest.fixture
def raced(project: Path) -> _Race:
    # One allowed Read first, so the Post has an event to record onto. Then 8 Pre hooks and one
    # Post run at once, each in its own process.
    seed = _python_hook(_event("s1", "Read", file_path="README.md"), project)
    assert seed.returncode == 0
    read = _event("s1", "Read", file_path="README.md")
    post_payload = {**read, "tool_response": "ok"}
    with ThreadPoolExecutor(max_workers=9) as pool:
        pres = [pool.submit(_python_hook, read, project) for _ in range(8)]
        post = pool.submit(_python_hook, post_payload, project, "--post")
        pre_codes = [future.result().returncode for future in pres]
        post_code = post.result().returncode
    lines = _trace_lines(project, "s1")
    return _Race([json.loads(line) for line in lines], pre_codes, post_code)


def _decisions(raced: _Race) -> list[dict[str, object]]:
    return [event for event in raced.events if event["kind"] == "decision"]


class TestParallelHooksKeepTheTraceWhole:
    def test_no_event_is_lost(self, raced: _Race) -> None:
        assert len(_decisions(raced)) == 9

    def test_the_result_is_one_appended_line(self, raced: _Race) -> None:
        results = [event for event in raced.events if event["kind"] == "result"]
        assert len(results) == 1

    def test_seq_values_are_unique_and_contiguous(self, raced: _Race) -> None:
        assert [event["seq"] for event in _decisions(raced)] == list(range(9))

    def test_every_parallel_pre_hook_exits_zero(self, raced: _Race) -> None:
        assert raced.pre_codes == [0] * 8

    def test_the_post_exits_zero(self, raced: _Race) -> None:
        assert raced.post_code == 0

    def test_exactly_one_event_holds_the_result(self, raced: _Race) -> None:
        assert sum(event["result"] is not None for event in raced.events) == 1


class TestRuleLoadingFailsClosed:
    def test_an_empty_rule_file_exits_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (project / "rules" / "coding.dw").write_text("")
        assert _pre(_event("s1", "Read", file_path="README.md"), monkeypatch) == 2

    def test_a_comment_only_rule_file_exits_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (project / "rules" / "coding.dw").write_text("# nothing here\n")
        assert _pre(_event("s1", "Read", file_path="README.md"), monkeypatch) == 2

    def test_empty_rules_name_the_cause_on_stderr(
        self, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (project / "rules" / "coding.dw").write_text("")
        _pre(_event("s1", "Read", file_path="README.md"), monkeypatch)
        assert "cannot load rules: no rules defined" in capsys.readouterr().err

    def test_the_same_rule_id_in_two_files_exits_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (project / "rules" / "copy.dw").write_text(CODING_RULES)
        assert _pre(_event("s1", "Read", file_path="README.md"), monkeypatch) == 2


class TestToolInputIsChecked:
    def test_an_unexpected_key_exits_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        event = _event("s1", "Read", file_path=".env", path="a")
        assert _pre(event, monkeypatch) == 2

    def test_an_unexpected_key_is_named_on_stderr(
        self, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _pre(_event("s1", "Read", file_path=".env", path="a"), monkeypatch)
        assert "unexpected tool_input key 'path'" in capsys.readouterr().err

    def test_a_known_optional_key_exits_zero(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        event = _event("s1", "Read", file_path="README.md", offset="1")
        assert _pre(event, monkeypatch) == 0

    def test_two_keys_mapping_to_one_argument_exit_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        table = ("read", {"file_path": "path", "alias": "path"})
        monkeypatch.setitem(hook_module._CLAUDE_CODE_TOOLS, "Read", table)
        event = _event("s1", "Read", file_path="README.md", alias="x")
        assert _pre(event, monkeypatch) == 2

    def test_a_non_object_tool_input_exits_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        payload = {"session_id": "s1", "tool_name": "Read", "tool_input": "README.md"}
        assert _pre(payload, monkeypatch) == 2

    def test_an_unmapped_tool_passes_through_unchanged(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert _pre(_event("s1", "Grep", pattern=".env"), monkeypatch) == 0


class TestStdinAndTraceFilesFailClosed:
    def test_stdin_over_the_cap_exits_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "stdin", io.StringIO("x" * (hook_module.MAX_STDIN_CHARS + 1)))
        assert main(["hook"]) == 2

    def test_stdin_over_the_cap_names_the_cause(
        self, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(sys, "stdin", io.StringIO("x" * (hook_module.MAX_STDIN_CHARS + 1)))
        main(["hook"])
        assert "exceeds" in capsys.readouterr().err

    def test_a_corrupt_trace_line_exits_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (project / "traces").mkdir()
        (project / "traces" / "s1.jsonl").write_text("garbage\n")
        assert _pre(_event("s1", "Read", file_path="README.md"), monkeypatch) == 2

    def test_a_symlinked_trace_exits_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = project / "elsewhere.jsonl"
        target.write_text("")
        (project / "traces").mkdir()
        (project / "traces" / "s1.jsonl").symlink_to(target)
        assert _pre(_event("s1", "Read", file_path="README.md"), monkeypatch) == 2

    def test_a_symlinked_trace_is_not_written_through(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = project / "elsewhere.jsonl"
        target.write_text("")
        (project / "traces").mkdir()
        (project / "traces" / "s1.jsonl").symlink_to(target)
        _pre(_event("s1", "Read", file_path="README.md"), monkeypatch)
        assert target.read_text() == ""

    def test_a_symlinked_lock_exits_two(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = project / "elsewhere.lock"
        target.write_text("")
        (project / "traces").mkdir()
        (project / "traces" / "s1.lock").symlink_to(target)
        assert _pre(_event("s1", "Read", file_path="README.md"), monkeypatch) == 2
