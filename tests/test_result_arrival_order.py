"""A result counts only for decisions made after it arrived, live and in replay, diff and learn.

Public issue 1: a result recorded late was written back onto its decision line, so replay credited
it to decisions made before it arrived. Results are now appended as their own lines (schema 2).
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Iterator
from itertools import count
from pathlib import Path

import pytest

from agent_greenflag.examples_support import REFUND_RULES
from agent_greenflag.gate import ResultNotRecordedError, SessionGate, rules_from_text
from agent_greenflag.model import Call, Event, Verdict, history_at
from agent_greenflag.replay import replay_session, run_replay
from agent_greenflag.rulediff import compare
from agent_greenflag.rules import parse_rules
from agent_greenflag.traces import TraceReader, read_events, write_events

TERMS: dict[str, object] = {"tool": "terms_response", "args": {"order": "A"}}
REFUND: dict[str, object] = {"tool": "refund", "args": {"order": "A", "amount": 10}}
ACCEPTED = {"order": "A", "accepted": True}
SAME_TIME = "2026-12-21T09:00:00+00:00"


def _gate(traces: Path, clock: Iterator[str] | None = None) -> SessionGate:
    rules = rules_from_text(REFUND_RULES)
    if clock is None:
        return SessionGate(rules, traces)
    return SessionGate(rules, traces, clock=lambda: next(clock))


def _ticking() -> Iterator[str]:
    for second in count():
        yield f"2026-12-21T09:00:{second:02d}+00:00"


@pytest.fixture
def overlap(tmp_path: Path) -> tuple[Path, list[bool]]:
    """The issue's example: terms, refund, then the terms result arrives, then refund again."""
    traces = tmp_path / "traces"
    gate = _gate(traces)
    live = [gate.decide("race", TERMS).allowed, gate.decide("race", REFUND).allowed]
    gate.record_result("race", TERMS, ACCEPTED)
    live.append(gate.decide("race", REFUND).allowed)
    return traces, live


class TestTheIssueExample:
    def test_live_denies_the_early_refund_and_allows_the_later_one(
        self, overlap: tuple[Path, list[bool]]
    ) -> None:
        assert overlap[1] == [True, False, True]

    def test_replay_gives_the_live_verdicts(self, overlap: tuple[Path, list[bool]]) -> None:
        traces, live = overlap
        events = read_events(traces / "race.jsonl")
        engine = rules_from_text(REFUND_RULES)
        replayed = replay_session("race", events, engine)
        assert replayed.blocked_count == 1
        assert replayed.first_block is not None
        assert replayed.first_block.seq == 1
        assert replayed.first_block.verdict.rule_ids == ("refund-needs-terms",)
        assert [event.verdict.allowed for event in events] == live

    def test_the_replay_command_exits_one_and_names_the_rule(
        self,
        overlap: tuple[Path, list[bool]],
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        rules = tmp_path / "refunds.dw"
        rules.write_text(REFUND_RULES, encoding="utf-8")
        code = run_replay([str(overlap[0]), "--rules", str(rules)])
        out = capsys.readouterr().out
        assert code == 1
        assert "rule=refund-needs-terms" in out
        assert "seq=1" in out

    def test_the_result_is_its_own_line_after_the_early_refund(
        self, overlap: tuple[Path, list[bool]]
    ) -> None:
        lines = (overlap[0] / "race.jsonl").read_text(encoding="utf-8").splitlines()
        kinds = [(json.loads(line)["kind"], json.loads(line)["seq"]) for line in lines]
        assert kinds == [("decision", 0), ("decision", 1), ("result", 0), ("decision", 2)]


class TestPointInTimeHistory:
    def test_a_pending_result_is_never_seen(self, tmp_path: Path) -> None:
        gate = _gate(tmp_path)
        gate.decide("s", TERMS)
        assert not gate.decide("s", REFUND).allowed
        events = read_events(tmp_path / "s.jsonl")
        assert events[0].result is None
        assert replay_session("s", events, rules_from_text(REFUND_RULES)).blocked_count == 1

    def test_equal_timestamps_keep_line_order(self, tmp_path: Path) -> None:
        clock = iter([SAME_TIME] * 10)
        gate = _gate(tmp_path, clock)
        live = [gate.decide("s", TERMS).allowed, gate.decide("s", REFUND).allowed]
        gate.record_result("s", TERMS, ACCEPTED)
        live.append(gate.decide("s", REFUND).allowed)
        events = read_events(tmp_path / "s.jsonl")
        assert {event.ts for event in events} == {SAME_TIME}
        replayed = replay_session("s", events, rules_from_text(REFUND_RULES))
        assert live == [True, False, True]
        assert replayed.blocked_count == 1

    def test_identical_concurrent_calls_each_get_their_own_arrival(self, tmp_path: Path) -> None:
        # Two identical terms calls are in flight. The first result answers the newest one, the
        # refund between the two results can see it, and the replay agrees.
        gate = _gate(tmp_path, _ticking())
        gate.decide("s", TERMS)
        gate.decide("s", TERMS)
        gate.record_result("s", TERMS, ACCEPTED)
        live = gate.decide("s", REFUND).allowed
        gate.record_result("s", TERMS, ACCEPTED)
        events = read_events(tmp_path / "s.jsonl")
        assert [event.result_at for event in events] == [3, 2, None]
        assert live is True
        replayed = replay_session("s", events, rules_from_text(REFUND_RULES))
        assert replayed.blocked_count == 0

    def test_null_result_completes_the_newest_identical_call(self, tmp_path: Path) -> None:
        gate = _gate(tmp_path)
        assert gate.decide("s", TERMS).allowed
        assert gate.decide("s", TERMS).allowed
        gate.record_result("s", TERMS, None)
        gate.record_result("s", TERMS, ACCEPTED)

        assert _gate(tmp_path).decide("s", REFUND).allowed
        events = read_events(tmp_path / "s.jsonl")
        assert [(e.result, e.result_at) for e in events[:2]] == [(ACCEPTED, 2), (None, 2)]
        assert replay_session("s", events, rules_from_text(REFUND_RULES)).blocked_count == 0

    @pytest.mark.parametrize("result", [None, ACCEPTED])
    def test_duplicate_completion_leaves_trace_unchanged(
        self, tmp_path: Path, result: object
    ) -> None:
        gate = _gate(tmp_path)
        assert gate.decide("s", TERMS).allowed
        gate.record_result("s", TERMS, result)
        path = tmp_path / "s.jsonl"
        before = path.read_bytes()
        with pytest.raises(ResultNotRecordedError, match="no allowed trace event awaits"):
            gate.record_result("s", TERMS, ACCEPTED)
        assert path.read_bytes() == before

    def test_reversed_completion_order_round_trips(self, tmp_path: Path) -> None:
        # The second call's result arrives first. Writing and reading keeps both arrivals.
        events = [
            _event(0, TERMS, ACCEPTED, result_at=3),
            _event(1, {"tool": "terms_response", "args": {"order": "B"}}, None),
            _event(2, REFUND, None),
        ]
        events[1] = _with_result(events[1], {"order": "B", "accepted": True}, result_at=2)
        path = tmp_path / "s.jsonl"
        write_events(path, events)
        assert read_events(path) == events
        kinds = [json.loads(line)["kind"] for line in path.read_text().splitlines()]
        assert kinds == ["decision", "decision", "result", "decision", "result"]
        replayed = replay_session("s", events, rules_from_text(REFUND_RULES))
        assert replayed.blocked_count == 1

    def test_history_at_hides_a_result_until_it_arrives(self) -> None:
        events = [_event(0, TERMS, ACCEPTED, result_at=2), _event(1, REFUND, None)]
        assert history_at(events, 1)[0].result is None
        assert history_at(events, 2)[0].result == ACCEPTED


class TestDiffAndLearnUseTheSameHistory:
    def test_diff_sees_the_result_only_after_it_arrived(
        self, overlap: tuple[Path, list[bool]]
    ) -> None:
        events = read_events(overlap[0] / "race.jsonl")
        refunds = parse_rules(REFUND_RULES, source="new")
        without_terms = [rule for rule in refunds if rule.rule_id != "refund-needs-terms"]
        diff = compare(without_terms, refunds, {"race": events})
        assert [(session.seq, session.denied_side) for session in diff.sessions] == [(1, "new")]


class TestLegacyTraces:
    def test_a_version_1_result_counts_for_every_later_decision(self, tmp_path: Path) -> None:
        legacy = {
            "schema_version": 1,
            "session": "old",
            "seq": 0,
            "ts": SAME_TIME,
            "tool": "terms_response",
            "args": {"order": "A"},
            "result": ACCEPTED,
            "verdict": {"allowed": True, "reason": "allowed"},
            "rule_ids": [],
        }
        refund = {**legacy, "seq": 1, "tool": "refund", "args": REFUND["args"], "result": None}
        path = tmp_path / "old.jsonl"
        path.write_text(json.dumps(legacy) + "\n" + json.dumps(refund) + "\n", encoding="utf-8")
        events = read_events(path)
        assert events[0].result_at is None
        with pytest.raises(ResultNotRecordedError, match="no allowed trace event awaits"):
            _gate(tmp_path).record_result("old", TERMS, None)
        _gate(tmp_path).record_result("old", REFUND, None)
        events = read_events(path)
        assert events[1].result_at == 2
        assert replay_session("old", events, rules_from_text(REFUND_RULES)).blocked_count == 0


class TestTheTraceIsAppendOnly:
    def test_recording_a_result_keeps_every_earlier_byte(self, tmp_path: Path) -> None:
        gate = _gate(tmp_path)
        gate.decide("s", TERMS)
        gate.decide("s", REFUND)
        before = (tmp_path / "s.jsonl").read_bytes()
        gate.record_result("s", TERMS, ACCEPTED)
        after = (tmp_path / "s.jsonl").read_bytes()
        assert after.startswith(before)
        assert after.count(b"\n") == before.count(b"\n") + 1

    def test_a_second_result_for_one_decision_is_refused_on_read(self, tmp_path: Path) -> None:
        gate = _gate(tmp_path)
        gate.decide("s", TERMS)
        gate.record_result("s", TERMS, ACCEPTED)
        path = tmp_path / "s.jsonl"
        last = path.read_text(encoding="utf-8").splitlines()[-1]
        with path.open("a", encoding="utf-8") as handle:
            handle.write(last + "\n")
        with pytest.raises(ValueError, match=r"s\.jsonl:3: decision seq 0 already has a result"):
            read_events(path)

    def test_a_result_for_no_decision_is_refused_on_read(self, tmp_path: Path) -> None:
        path = tmp_path / "s.jsonl"
        record = {
            "schema_version": 2,
            "kind": "result",
            "session": "s",
            "seq": 4,
            "ts": "",
            "result": 1,
        }
        path.write_text(json.dumps(record) + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match=r"s\.jsonl:1: result for seq 4 answers no earlier"):
            read_events(path)

    def test_a_cut_off_last_line_is_reported(self, tmp_path: Path) -> None:
        gate = _gate(tmp_path)
        gate.decide("s", TERMS)
        path = tmp_path / "s.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write('{"schema_version": 2, "kind": "res')
        with pytest.raises(ValueError, match=r"s\.jsonl:2: invalid JSON"):
            read_events(path)


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
class TestNewTracesAreOwnerOnly:
    def test_the_folder_and_file_are_owner_only(self, tmp_path: Path) -> None:
        traces = tmp_path / "traces"
        _gate(traces).decide("s", TERMS)
        assert stat.S_IMODE(traces.stat().st_mode) == 0o700
        assert stat.S_IMODE((traces / "s.jsonl").stat().st_mode) == 0o600


def _event(
    seq: int, call: dict[str, object], result: object, result_at: int | None = None
) -> Event:
    args = call["args"]
    assert isinstance(args, dict)
    return Event(
        session="s",
        seq=seq,
        ts=f"2026-12-21T09:00:0{seq}+00:00",
        call=Call(tool=str(call["tool"]), args=args),
        result=result,
        verdict=Verdict(allowed=True, rule_ids=(), reason="allowed"),
        result_at=result_at,
        result_ts="" if result_at is None else f"2026-12-21T09:01:0{seq}+00:00",
    )


def _with_result(event: Event, result: object, *, result_at: int) -> Event:
    return Event(
        session=event.session,
        seq=event.seq,
        ts=event.ts,
        call=event.call,
        result=result,
        verdict=event.verdict,
        result_at=result_at,
        result_ts="2026-12-21T09:01:30+00:00",
    )


class TestTheIncrementalReader:
    def test_each_read_matches_a_full_read(self, tmp_path: Path) -> None:
        gate = _gate(tmp_path, _ticking())
        path = tmp_path / "s.jsonl"
        reader = TraceReader(path)
        for _ in range(3):
            gate.decide("s", TERMS)
            assert reader.read() == read_events(path)
            gate.record_result("s", TERMS, ACCEPTED)
            assert reader.read() == read_events(path)

    def test_a_rewritten_file_is_read_from_the_top(self, tmp_path: Path) -> None:
        gate = _gate(tmp_path, _ticking())
        path = tmp_path / "s.jsonl"
        reader = TraceReader(path)
        gate.decide("s", TERMS)
        gate.decide("s", REFUND)
        reader.read()
        # Same inode, same length, different content: the last line read no longer matches.
        events = read_events(path)
        write_events(path, [events[1], events[0]])
        assert [event.call.tool for event in reader.read()] == ["refund", "terms_response"]

    def test_a_replaced_file_is_read_from_the_top(self, tmp_path: Path) -> None:
        gate = _gate(tmp_path, _ticking())
        path = tmp_path / "s.jsonl"
        reader = TraceReader(path)
        gate.decide("s", TERMS)
        reader.read()
        other = tmp_path / "other.jsonl"
        write_events(other, [])
        other.replace(path)
        assert reader.read() == []

    def test_a_bad_line_leaves_the_reader_able_to_retry(self, tmp_path: Path) -> None:
        gate = _gate(tmp_path, _ticking())
        path = tmp_path / "s.jsonl"
        reader = TraceReader(path)
        gate.decide("s", TERMS)
        reader.read()
        good = path.read_bytes()
        with path.open("ab") as handle:
            handle.write(b"{oops\n")
        with pytest.raises(ValueError, match=r"s\.jsonl:2: invalid JSON"):
            reader.read()
        path.write_bytes(good)
        assert len(reader.read()) == 1
