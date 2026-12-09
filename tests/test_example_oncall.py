"""STORY-019: the oncall example data, judged by the real engine and the real input loaders."""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import pytest

from agent_greenflag.console_script import CONSOLE_SCRIPT
from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.examples import oncall
from agent_greenflag.examples.rules import ONCALL_RULES
from agent_greenflag.learn.interventions import read_interventions
from agent_greenflag.model import Event
from agent_greenflag.prove.properties import load_properties
from agent_greenflag.prove.tool_model import check_references, load_tools
from agent_greenflag.replay import replay_session
from agent_greenflag.rules import load_rules, parse_rules

PLANTED_IDS = {session for pattern in oncall.PLANTED for session in pattern.incident_sessions}
SUPPORT_MINIMUM = 5


PLANTED_RULES = "\n".join(pattern.rule for pattern in oncall.PLANTED)
CHECK_TIMEOUT_SECONDS = 120


class CheckRun(NamedTuple):
    code: int
    out: str


def _blocked_sessions(built: list[list[Event]], rules: str) -> set[str]:
    engine = BuiltinEngine(parse_rules(rules, source="oncall"))
    replays = (replay_session(events[0].session, events, engine) for events in built)
    return {replay.session for replay in replays if replay.would_be_blocked}


def _services_calling(events: list[Event], tool: str) -> list[str]:
    """The service argument of every call to tool."""
    return [str(event.call.args["service"]) for event in events if event.call.tool == tool]


def _supporting(built: list[list[Event]], guarded: str, guard: str) -> int:
    """Clean sessions that call guarded and checked the same service with guard first."""
    count = 0
    for events in built:
        if events[0].session in PLANTED_IDS:
            continue
        seen: set[str] = set()
        for event in events:
            if event.call.tool == guard:
                seen.add(str(event.call.args["service"]))
            if event.call.tool == guarded and event.call.args["service"] in seen:
                count += 1
                break
    return count


@pytest.mark.parametrize("seed", [1, 2])
class TestEachSeed:
    def test_there_are_fifty_sessions(self, seed: int) -> None:
        assert len(oncall.sessions(seed)) == 50

    def test_session_ids_are_unique(self, seed: int) -> None:
        ids = [events[0].session for events in oncall.sessions(seed)]
        assert len(set(ids)) == 50

    def test_the_planted_rules_block_only_the_incident_sessions(self, seed: int) -> None:
        assert _blocked_sessions(oncall.sessions(seed), PLANTED_RULES) == PLANTED_IDS

    def test_the_baseline_rules_block_no_session(self, seed: int) -> None:
        assert _blocked_sessions(oncall.sessions(seed), ONCALL_RULES) == set()

    def test_no_session_records_a_denial(self, seed: int) -> None:
        recorded = [e for events in oncall.sessions(seed) for e in events if not e.verdict.allowed]
        assert recorded == []

    def test_every_session_opens_with_get_metrics(self, seed: int) -> None:
        openers = {events[0].call.tool for events in oncall.sessions(seed)}
        assert openers == {"get_metrics"}

    def test_the_same_seed_gives_the_same_sessions(self, seed: int) -> None:
        assert oncall.sessions(seed) == oncall.sessions(seed)

    def test_the_same_seed_gives_the_same_interventions(self, seed: int) -> None:
        assert oncall.interventions(seed) == oncall.interventions(seed)

    def test_rollback_has_enough_supporting_sessions(self, seed: int) -> None:
        built = oncall.sessions(seed)
        assert _supporting(built, "rollback", "health_check") >= SUPPORT_MINIMUM

    def test_scale_down_has_enough_supporting_sessions(self, seed: int) -> None:
        built = oncall.sessions(seed)
        assert _supporting(built, "scale_down", "ticket_lookup") >= SUPPORT_MINIMUM

    def test_restart_has_enough_supporting_sessions(self, seed: int) -> None:
        built = oncall.sessions(seed)
        clean = [events for events in built if events[0].session not in PLANTED_IDS]
        restarting = sum(1 for events in clean if _services_calling(events, "restart"))
        assert restarting >= SUPPORT_MINIMUM

    def test_post_note_always_follows_draft_note(self, seed: int) -> None:
        orders = [
            (tools.index("draft_note"), tools.index("post_note"))
            for tools in ([e.call.tool for e in events] for events in oncall.sessions(seed))
            if "post_note" in tools and "draft_note" in tools
        ]
        assert sum(1 for draft, post in orders if draft < post) == 50

    def test_the_planted_incident_sessions_are_flagged_in_interventions(self, seed: int) -> None:
        flagged = {str(row["session"]) for row in oncall.interventions(seed)}
        assert flagged == PLANTED_IDS


def test_seed_one_and_seed_two_differ() -> None:
    assert oncall.sessions(1) != oncall.sessions(2)


def test_every_planted_pattern_has_two_incident_sessions() -> None:
    assert [len(pattern.incident_sessions) for pattern in oncall.PLANTED] == [2, 2, 2]


def test_every_guarded_tool_is_called_in_a_planted_pattern() -> None:
    assert Counter(pattern.tool for pattern in oncall.PLANTED) == Counter(
        {"rollback": 1, "scale_down": 1, "restart": 1}
    )


def test_the_baseline_rules_hold_no_planted_condition() -> None:
    assert [p.rule_id for p in oncall.PLANTED if p.condition in ONCALL_RULES] == []


def test_the_baseline_rules_hold_no_planted_rule_id() -> None:
    shipped = {rule.rule_id for rule in parse_rules(ONCALL_RULES, source="oncall")}
    assert shipped & {pattern.rule_id for pattern in oncall.PLANTED} == set()


def test_the_restart_condition_uses_the_budget() -> None:
    assert oncall.PLANTED[2].condition.endswith(f">= {oncall.BUDGET}")


def test_the_planted_rules_parse() -> None:
    assert len(parse_rules(PLANTED_RULES, source="planted")) == 3


def test_interventions_rows_read_back_through_the_interventions_reader(tmp_path: Path) -> None:
    lines = [json.dumps(row, sort_keys=True) for row in oncall.interventions(2)]
    (tmp_path / "interventions.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert {item.session for item in read_interventions(tmp_path)} == PLANTED_IDS


def _starter_folder(root: Path) -> Path:
    (root / "rules").mkdir()
    (root / "rules" / "oncall.dw").write_text("version 1\n" + ONCALL_RULES + "\n", encoding="utf-8")
    (root / "properties.yaml").write_text(oncall.PROPERTIES, encoding="utf-8")
    (root / "tools.yaml").write_text(oncall.TOOLS, encoding="utf-8")
    return root


def test_starter_inputs_name_only_declared_tools(tmp_path: Path) -> None:
    root = _starter_folder(tmp_path)
    rules = load_rules(root / "rules" / "oncall.dw")
    properties = load_properties(root / "properties.yaml")
    tools = load_tools(root / "tools.yaml")
    checked = check_references(
        tools, rules, properties, root / "rules" / "oncall.dw", root / "properties.yaml"
    )
    assert checked == ("post_note", "rollback", "scale_down")


@pytest.fixture(scope="module")
def check_run(tmp_path_factory: pytest.TempPathFactory) -> CheckRun:
    root = _starter_folder(tmp_path_factory.mktemp("oncall-check"))
    done = subprocess.run(
        [str(CONSOLE_SCRIPT), "check"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=CHECK_TIMEOUT_SECONDS,
        check=False,
    )
    return CheckRun(done.returncode, done.stdout)


def test_check_on_the_starter_folder_exits_zero(check_run: CheckRun) -> None:
    assert check_run.code == 0


def test_check_on_the_starter_folder_proves_all_three_properties(check_run: CheckRun) -> None:
    assert check_run.out.count("proved to depth") == 3


def _tool_sequences(seed: int) -> set[tuple[str, ...]]:
    return {tuple(e.call.tool for e in events) for events in oncall.sessions(seed)}


def test_seed_two_shares_no_tool_sequence_with_seed_one() -> None:
    assert _tool_sequences(1) & _tool_sequences(2) == set()


def test_seed_two_has_a_different_incident_shape() -> None:
    by_id = {events[0].session: [e.call.tool for e in events] for events in oncall.sessions(2)}
    assert by_id["oncall-07"][-4:] != [e.call.tool for e in oncall.sessions(1)[6]][-4:]


def test_seed_two_calls_the_guard_after_the_guarded_tool_in_an_incident() -> None:
    tools = [e.call.tool for e in oncall.sessions(2)[6]]
    assert tools.index("health_check") > tools.index("rollback")


def test_seed_one_is_unchanged() -> None:
    first = [e.call.tool for e in oncall.sessions(1)[0]]
    assert first == ["get_metrics", "health_check", "rollback", "draft_note", "post_note"]
