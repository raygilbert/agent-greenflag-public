"""STORY-031 to STORY-035: `within` time windows in rules, the gate, replay and check.

Entry points: the installed `greenflag` console script, and `Gate` with a fake clock.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest

from agent_greenflag.console_script import CONSOLE_SCRIPT
from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.gate.core import Gate
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.rules import parse_rules
from agent_greenflag.traces import write_events

SUBPROCESS_TIMEOUT_SECONDS = 60
PARSE = "T61 version 2 and within in rules.py"
GATE = "T63 gate passes now to the engine"
REPLAY = "T64 replay passes now=event.ts"
SKEW = "T65 clock-skew denial reason"
CHECK = "T72 check proves windowed rules"
BUDGET = (
    "forbid restart-budget on restart when count restart where arg.service == call.service >= 3 "
    'within 1h say "too many restarts"\n'
)
V2 = "version 2\n" + BUDGET
V1 = "version 1\n" + BUDGET


class Run(NamedTuple):
    code: int
    out: str
    err: str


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


def _restart(seq: int, ts: str) -> Event:
    return Event(
        session="s1",
        seq=seq,
        ts=ts,
        call=Call(tool="restart", args={"service": "api"}),
        result={"ok": True},
        verdict=Verdict(allowed=True, rule_ids=(), reason=""),
    )


def _trace_workspace(root: Path, rules: str, stamps: list[str]) -> Path:
    (root / "rules").mkdir()
    (root / "rules" / "r.dw").write_text(rules)
    (root / "traces").mkdir()
    write_events(root / "traces" / "s1.jsonl", [_restart(i, ts) for i, ts in enumerate(stamps)])
    return root


def _replay(root: Path) -> Run:
    return _run(root, "replay", "traces/", "--rules", "rules/")


def _decide(history_stamps: list[str], now: str) -> Verdict:
    """The gate's verdict on a fourth restart at `now`, with a fixed clock."""
    gate = Gate(BuiltinEngine(parse_rules(V2)), clock=lambda: now)
    history = [_restart(i, ts) for i, ts in enumerate(history_stamps)]
    return gate.decide(history, {"tool": "restart", "args": {"service": "api"}})


HOUR = ["2026-12-04T10:00:00Z", "2026-12-04T10:10:00Z", "2026-12-04T10:20:00Z"]
DAY = ["2026-12-04T06:00:00Z", "2026-12-04T12:00:00Z", "2026-12-04T18:00:00Z"]


class TestVersionTwoRules:
    """Scenario: `within` is only valid in a version 2 file."""

    @pytest.mark.skip(reason=PARSE)
    def test_a_version_2_file_loads(self, tmp_path: Path) -> None:
        root = _trace_workspace(tmp_path, V2, ["2026-12-04T10:00:00Z"])
        assert _replay(root).code != 2

    @pytest.mark.skip(reason=PARSE)
    def test_a_version_1_file_without_within_is_unchanged(self, tmp_path: Path) -> None:
        plain = 'version 1\nforbid no-api on restart when call.service == "x" say "no"\n'
        root = _trace_workspace(tmp_path, plain, ["2026-12-04T10:00:00Z"])
        assert _replay(root).code == 0

    @pytest.mark.skip(reason=PARSE)
    def test_within_in_a_version_1_file_exits_two(self, tmp_path: Path) -> None:
        root = _trace_workspace(tmp_path, V1, ["2026-12-04T10:00:00Z"])
        assert _replay(root).code == 2

    @pytest.mark.skip(reason=PARSE)
    def test_within_in_a_version_1_file_says_needs_version_2(self, tmp_path: Path) -> None:
        root = _trace_workspace(tmp_path, V1, ["2026-12-04T10:00:00Z"])
        assert "needs version 2" in _replay(root).err

    @pytest.mark.skip(reason=PARSE)
    def test_a_zero_window_exits_two(self, tmp_path: Path) -> None:
        root = _trace_workspace(tmp_path, V2.replace("within 1h", "within 0h"), [])
        assert _replay(root).code == 2

    @pytest.mark.skip(reason=PARSE)
    def test_an_oversized_window_exits_two(self, tmp_path: Path) -> None:
        root = _trace_workspace(tmp_path, V2.replace("within 1h", "within 400d"), [])
        assert _replay(root).code == 2


class TestTheGateEnforcesTheWindow:
    """Scenario: three restarts, then a fourth."""

    @pytest.mark.skip(reason=GATE)
    def test_the_fourth_restart_in_an_hour_is_denied(self) -> None:
        assert not _decide(HOUR, "2026-12-04T10:30:00Z").allowed

    @pytest.mark.skip(reason=GATE)
    def test_restarts_spread_over_a_day_are_allowed(self) -> None:
        assert _decide(DAY, "2026-12-04T23:00:00Z").allowed

    @pytest.mark.skip(reason=GATE)
    def test_the_boundary_is_inclusive(self) -> None:
        assert not _decide(HOUR, "2026-12-04T11:00:00Z").allowed

    @pytest.mark.skip(reason=GATE)
    def test_one_second_past_the_boundary_is_allowed(self) -> None:
        assert _decide(HOUR, "2026-12-04T11:20:01Z").allowed

    @pytest.mark.skip(reason=GATE)
    def test_an_unreadable_clock_denies(self) -> None:
        def broken() -> str:
            raise OSError("no clock")

        gate = Gate(BuiltinEngine(parse_rules(V2)), clock=broken)
        verdict = gate.decide(
            [_restart(i, ts) for i, ts in enumerate(HOUR)],
            {"tool": "restart", "args": {"service": "api"}},
        )
        assert not verdict.allowed


class TestReplayReadsEachEventsOwnTime:
    """Scenario: stamped traces replayed under the same rule."""

    @pytest.mark.skip(reason=REPLAY)
    def test_four_restarts_in_half_an_hour_are_blocked(self, tmp_path: Path) -> None:
        stamps = [f"2026-12-04T10:{m:02d}:00Z" for m in (0, 10, 20, 30)]
        assert _replay(_trace_workspace(tmp_path, V2, stamps)).code == 1

    @pytest.mark.skip(reason=REPLAY)
    def test_four_restarts_a_day_apart_are_not_blocked(self, tmp_path: Path) -> None:
        stamps = [f"2026-12-0{d}T10:00:00Z" for d in (1, 2, 3, 4)]
        assert _replay(_trace_workspace(tmp_path, V2, stamps)).code == 0

    @pytest.mark.skip(reason=REPLAY)
    def test_events_without_a_timestamp_show_as_blocked(self, tmp_path: Path) -> None:
        stamps = ["", "", "", ""]
        assert _replay(_trace_workspace(tmp_path, V2, stamps)).code == 1


class TestAClockProblemIsNamed:
    """Scenario (delight): the denial says why."""

    @pytest.mark.skip(reason=SKEW)
    def test_a_future_dated_event_is_named(self) -> None:
        verdict = _decide(
            ["2026-12-04T10:00:00Z", "2026-12-04T10:10:00Z", "2027-01-01T00:00:00Z"],
            "2026-12-04T10:30:00Z",
        )
        assert "timestamp" in verdict.reason

    @pytest.mark.skip(reason=SKEW)
    def test_an_unreadable_clock_is_named(self) -> None:
        def broken() -> str:
            raise OSError("no clock")

        gate = Gate(BuiltinEngine(parse_rules(V2)), clock=broken)
        verdict = gate.decide(
            [_restart(i, ts) for i, ts in enumerate(HOUR)],
            {"tool": "restart", "args": {"service": "api"}},
        )
        assert "clock" in verdict.reason


class TestCheckProvesWindowedRules:
    """Scenario: check over a version 2 rule with a within property."""

    @staticmethod
    def _checkable(root: Path, prop: str) -> Path:
        (root / "rules").mkdir()
        (root / "rules" / "r.dw").write_text(V2)
        (root / "tools.yaml").write_text(
            "schema_version: 2\ntools:\n  restart:\n    args:\n      service: string\n"
        )
        (root / "properties.yaml").write_text(f"schema_version: 1\nproperties:\n{prop}")
        return root

    @pytest.mark.skip(reason=CHECK)
    def test_a_property_the_rule_implies_passes(self, tmp_path: Path) -> None:
        prop = (
            "  - id: three-restarts-an-hour\n"
            "    text: A fourth restart of a service within an hour is never allowed.\n"
            "    never: restart when count restart where arg.service == call.service >= 3 "
            "within 1h\n"
        )
        assert _run(self._checkable(tmp_path, prop), "check").code == 0

    @pytest.mark.skip(reason=CHECK)
    def test_a_property_the_rule_does_not_imply_fails(self, tmp_path: Path) -> None:
        prop = (
            "  - id: two-restarts-an-hour\n"
            "    text: A third restart of a service within an hour is never allowed.\n"
            "    never: restart when count restart where arg.service == call.service >= 2 "
            "within 1h\n"
        )
        assert _run(self._checkable(tmp_path, prop), "check").code == 1

    @pytest.mark.skip(reason=CHECK)
    def test_the_counterexample_shows_a_utc_time(self, tmp_path: Path) -> None:
        prop = (
            "  - id: two-restarts-an-hour\n"
            "    text: A third restart of a service within an hour is never allowed.\n"
            "    never: restart when count restart where arg.service == call.service >= 2 "
            "within 1h\n"
        )
        assert "Z" in _run(self._checkable(tmp_path, prop), "check").out
