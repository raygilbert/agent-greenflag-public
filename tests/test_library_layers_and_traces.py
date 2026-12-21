"""Two library needs found by an integration: layering rule packs, and exporting history.

An application can keep a project's rules and one tenant's rules apart and load both. An
application that keeps its own history (a Gate caller) can write it in the trace format, so
replay, learn and mark read it as they read the hook's traces.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_greenflag.gate import (
    Call,
    Event,
    Gate,
    RuleLoadError,
    TraceFormatError,
    Verdict,
    load_rules,
    read_events,
    write_events,
)
from agent_greenflag.replay import run_replay

PROJECT = 'forbid no-rm on bash when call.command matches "rm*" say "no rm"\n'
TENANT = 'forbid no-curl on bash when call.command matches "curl*" say "no curl"\n'


def _packs(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "project"
    tenant = tmp_path / "tenant"
    project.mkdir()
    tenant.mkdir()
    (project / "base.dw").write_text(PROJECT, encoding="utf-8")
    (tenant / "extra.dw").write_text(TENANT, encoding="utf-8")
    return project, tenant


class TestLayeredRules:
    def test_rules_from_every_path_apply(self, tmp_path: Path) -> None:
        project, tenant = _packs(tmp_path)
        gate = Gate(load_rules(project, tenant))
        assert not gate.decide([], {"tool": "bash", "args": {"command": "rm a"}}).allowed
        assert not gate.decide([], {"tool": "bash", "args": {"command": "curl x"}}).allowed
        assert gate.decide([], {"tool": "bash", "args": {"command": "ls"}}).allowed

    def test_one_path_still_works(self, tmp_path: Path) -> None:
        project, _ = _packs(tmp_path)
        gate = Gate(load_rules(project))
        assert gate.decide([], {"tool": "bash", "args": {"command": "curl x"}}).allowed

    def test_a_rule_id_repeated_across_paths_is_refused(self, tmp_path: Path) -> None:
        project, tenant = _packs(tmp_path)
        (tenant / "clash.dw").write_text(PROJECT.replace("no-rm", "NO-RM"), encoding="utf-8")
        with pytest.raises(RuleLoadError, match="(?i)no-rm"):
            load_rules(project, tenant)

    def test_a_path_with_no_rules_is_refused(self, tmp_path: Path) -> None:
        project, _ = _packs(tmp_path)
        empty = tmp_path / "empty"
        empty.mkdir()
        with pytest.raises(RuleLoadError):
            load_rules(project, empty)


class TestTraceExport:
    def test_written_history_reads_back_and_replays(self, tmp_path: Path) -> None:
        ok = Verdict(allowed=True, rule_ids=(), reason="allowed")
        events = [
            Event("s-1", 0, "2026-12-21T12:00:00Z", Call("bash", {"command": "rm a"}), "done", ok),
            Event("s-1", 1, "2026-12-21T12:00:05Z", Call("bash", {"command": "ls"}), None, ok),
        ]
        traces = tmp_path / "traces"
        traces.mkdir()
        write_events(traces / "s-1.jsonl", events)
        assert read_events(traces / "s-1.jsonl") == events
        (tmp_path / "rules.dw").write_text(PROJECT, encoding="utf-8")
        assert run_replay([str(traces), "--rules", str(tmp_path / "rules.dw")]) == 1

    def test_a_bad_line_names_file_and_line(self, tmp_path: Path) -> None:
        path = tmp_path / "s.jsonl"
        path.write_text('{"schema_version": 2}\n', encoding="utf-8")
        with pytest.raises(TraceFormatError, match=r"s\.jsonl:1"):
            read_events(path)
