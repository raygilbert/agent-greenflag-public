"""Issue 32: `greenflag diff OLD NEW --prove` compares two rule sets with the solver, bounded.

Unit tests drive prove.policydiff.compare_policies; CLI tests run agent_greenflag.cli.main in
process. The reproduction fixture is the refunds starter with refund-session-cap removed.
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from agent_greenflag.cli import main
from agent_greenflag.examples import refunds
from agent_greenflag.examples.rules import REFUND_RULES
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.prove import policydiff
from agent_greenflag.prove.policydiff import (
    Direction,
    Overall,
    PolicyComparison,
    SearchStatus,
    compare_policies,
    confirm_divergence,
)
from agent_greenflag.prove.solver import Found, Unknown, find_divergence
from agent_greenflag.prove.tool_model import ToolModel, load_tools
from agent_greenflag.rules import Rule, parse_rules
from agent_greenflag.timestamps import epoch_seconds
from agent_greenflag.traces import read_events

TIMEOUT_S = 60.0
CAP_RULE = "refund-session-cap"
OLD_REFUNDS = REFUND_RULES
NEW_REFUNDS = "\n".join(line for line in REFUND_RULES.splitlines() if CAP_RULE not in line)
AB_TOOLS = """\
schema_version: 2
tools:
  - name: a
    args:
      n: integer
    result:
      ok: boolean
    ensures:
      - result.ok == true
  - name: b
    args:
      n: integer
"""
TERMS_TOOLS = """\
schema_version: 2
tools:
  - name: refund
    args:
      order: string
  - name: terms
    args:
      order: string
    result:
      accepted: boolean
"""


def _tools(tmp_path: Path, text: str) -> ToolModel:
    path = tmp_path / "tools.yaml"
    path.write_text(text)
    return load_tools(path)


def _rules(text: str) -> tuple[Rule, ...]:
    return parse_rules(text, source="test")


def _solver(
    denying: Sequence[Rule],
    allowing: Sequence[Rule],
    tools: ToolModel,
    steps: int,
    deadline: float,
    session: str,
) -> Found | Unknown | None:
    return find_divergence(
        denying, allowing, tools, steps=steps, deadline=deadline, session=session
    )


def _compare(
    tmp_path: Path,
    tools: str,
    old: str,
    new: str,
    depth: int,
    search: policydiff.Searcher = _solver,
) -> PolicyComparison:
    return compare_policies(
        _rules(old),
        _rules(new),
        _tools(tmp_path, tools),
        depth=depth,
        timeout_s=TIMEOUT_S,
        search=search,
    )


class TestReproductionFixture:
    """The refunds starter without its session cap, compared with the full starter."""

    def test_depth_two_is_more_permissive_with_a_two_call_witness(self, tmp_path: Path) -> None:
        result = _compare(tmp_path, refunds.TOOLS, OLD_REFUNDS, NEW_REFUNDS, 2)
        assert result.overall is Overall.MORE_PERMISSIVE
        found = result.newly_allowed
        assert found.status is SearchStatus.FOUND
        assert found.witness is not None
        events = found.witness.events
        assert [e.call.tool for e in events] == ["terms_response", "refund"]
        assert found.witness.old[-1].rule_ids == (CAP_RULE,)
        assert not found.witness.old[-1].allowed
        assert found.witness.new[-1].allowed
        assert all(v.allowed for v in (*found.witness.old[:-1], *found.witness.new[:-1]))

    def test_the_other_direction_is_searched_to_the_full_depth(self, tmp_path: Path) -> None:
        result = _compare(tmp_path, refunds.TOOLS, OLD_REFUNDS, NEW_REFUNDS, 2)
        assert result.newly_denied.status is SearchStatus.ABSENT
        assert result.newly_denied.completed_depth == 2

    def test_the_last_call_has_no_result(self, tmp_path: Path) -> None:
        result = _compare(tmp_path, refunds.TOOLS, OLD_REFUNDS, NEW_REFUNDS, 2)
        assert result.newly_allowed.witness is not None
        events = result.newly_allowed.witness.events
        assert events[-1].result is None
        assert events[0].result_at == 1

    def test_reversed_inputs_are_less_permissive(self, tmp_path: Path) -> None:
        result = _compare(tmp_path, refunds.TOOLS, NEW_REFUNDS, OLD_REFUNDS, 2)
        assert result.overall is Overall.LESS_PERMISSIVE
        assert result.newly_denied.witness is not None
        assert result.newly_denied.witness.new[-1].rule_ids == (CAP_RULE,)

    def test_depth_one_is_equivalent_only_to_depth_one(self, tmp_path: Path) -> None:
        result = _compare(tmp_path, refunds.TOOLS, OLD_REFUNDS, NEW_REFUNDS, 1)
        assert result.overall is Overall.EQUIVALENT
        assert [r.completed_depth for r in result.results] == [1, 1]


class TestEquivalence:
    def test_identical_policies_are_equivalent(self, tmp_path: Path) -> None:
        result = _compare(tmp_path, refunds.TOOLS, OLD_REFUNDS, OLD_REFUNDS, 3)
        assert result.overall is Overall.EQUIVALENT

    def test_a_message_only_change_is_equivalent(self, tmp_path: Path) -> None:
        reworded = OLD_REFUNDS.replace("Show the terms first.", "Ask for the terms.")
        assert reworded != OLD_REFUNDS
        result = _compare(tmp_path, refunds.TOOLS, OLD_REFUNDS, reworded, 3)
        assert result.overall is Overall.EQUIVALENT

    def test_a_renamed_rule_alone_is_equivalent(self, tmp_path: Path) -> None:
        renamed = OLD_REFUNDS.replace(CAP_RULE, "refund-cap-renamed")
        result = _compare(tmp_path, refunds.TOOLS, OLD_REFUNDS, renamed, 3)
        assert result.overall is Overall.EQUIVALENT


class TestMixed:
    def test_opposite_changes_on_two_tools_are_mixed(self, tmp_path: Path) -> None:
        old = "forbid no-a on a when call.n > 5"
        new = "forbid no-b on b when call.n > 5"
        result = _compare(tmp_path, AB_TOOLS, old, new, 2)
        assert result.overall is Overall.MIXED
        allowed, denied = result.newly_allowed.witness, result.newly_denied.witness
        assert allowed is not None
        assert denied is not None
        assert [e.call.tool for e in allowed.events] == ["a"]
        assert [e.call.tool for e in denied.events] == ["b"]


class TestPrefixAndSharedState:
    def test_a_prefix_denied_by_one_side_cannot_make_a_later_difference(
        self, tmp_path: Path
    ) -> None:
        # NEW never lets `a` run, so the `b after a` that OLD denies can never be reached by NEW.
        old = "forbid b-after-a on b when seen a"
        new = "forbid no-a on a"
        result = _compare(tmp_path, AB_TOOLS, old, new, 3)
        assert result.newly_allowed.status is SearchStatus.ABSENT
        assert result.newly_allowed.completed_depth == 3
        assert result.newly_denied.witness is not None
        assert [e.call.tool for e in result.newly_denied.witness.events] == ["a"]

    def test_both_sides_see_the_same_results(self, tmp_path: Path) -> None:
        # Separate results per side would let one side see accepted terms and the other not.
        old = "forbid r1 on refund when unseen terms where result.accepted == true"
        new = "forbid r2 on refund when unseen terms where result.accepted == true"
        result = _compare(tmp_path, TERMS_TOOLS, old, new, 3)
        assert result.overall is Overall.EQUIVALENT

    def test_ensures_facts_bind_earlier_results(self, tmp_path: Path) -> None:
        # a's result.ok is always true, so OLD's rule can never fire and NEW has no rules.
        old = "forbid x on b when seen a where result.ok == false"
        result = compare_policies(
            _rules(old), (), _tools(tmp_path, AB_TOOLS), depth=3, timeout_s=TIMEOUT_S
        )
        assert result.overall is Overall.EQUIVALENT

    def test_without_ensures_the_same_rule_does_differ(self, tmp_path: Path) -> None:
        loose = AB_TOOLS.replace("    ensures:\n      - result.ok == true\n", "")
        old = "forbid x on b when seen a where result.ok == false"
        result = compare_policies(
            _rules(old), (), _tools(tmp_path, loose), depth=3, timeout_s=TIMEOUT_S
        )
        assert result.overall is Overall.MORE_PERMISSIVE
        assert result.newly_allowed.witness is not None
        first = result.newly_allowed.witness.events[0]
        assert first.result == {"ok": False}


class TestTimeWindows:
    OLD = "version 2\nforbid w on b when seen a within 60s"

    def test_a_wider_window_is_less_permissive_at_the_boundary(self, tmp_path: Path) -> None:
        new = "version 2\nforbid w on b when seen a within 120s"
        result = _compare(tmp_path, AB_TOOLS, self.OLD, new, 2)
        assert result.overall is Overall.LESS_PERMISSIVE
        witness = result.newly_denied.witness
        assert witness is not None
        first, last = (epoch_seconds(e.ts) for e in witness.events)
        assert first is not None
        assert last is not None
        assert 60 < last - first <= 120

    def test_the_same_window_is_equivalent(self, tmp_path: Path) -> None:
        result = _compare(tmp_path, AB_TOOLS, self.OLD, self.OLD, 2)
        assert result.overall is Overall.EQUIVALENT


class TestIncomplete:
    def test_an_unsupported_pattern_is_unknown_never_equivalent(self, tmp_path: Path) -> None:
        tools = "schema_version: 2\ntools:\n  - name: b\n    args:\n      s: string\n"
        rule = 'forbid odd on b when call.s matches "[ab]*"'
        result = _compare(tmp_path, tools, rule, rule, 2)
        assert result.overall is Overall.INCOMPLETE
        assert result.newly_allowed.status is SearchStatus.UNKNOWN
        assert "not encodable" in (result.newly_allowed.reason or "")

    def test_a_timeout_keeps_the_witness_of_the_other_direction(self, tmp_path: Path) -> None:
        def search(
            denying: Sequence[Rule],
            allowing: Sequence[Rule],
            tools: ToolModel,
            steps: int,
            deadline: float,
            session: str,
        ) -> Found | Unknown | None:
            if session == "diff-newly-denied":
                return Unknown("timeout")
            return _solver(denying, allowing, tools, steps, deadline, session)

        result = _compare(tmp_path, refunds.TOOLS, OLD_REFUNDS, NEW_REFUNDS, 2, search=search)
        assert result.overall is Overall.INCOMPLETE
        assert result.newly_allowed.status is SearchStatus.FOUND
        assert result.newly_denied.status is SearchStatus.UNKNOWN
        assert result.newly_denied.completed_depth == 0
        assert policydiff.exit_code(result) == 2

    def test_a_search_that_runs_out_of_its_share_is_retried_once(self, tmp_path: Path) -> None:
        calls: list[tuple[str, int]] = []

        def search(
            denying: Sequence[Rule],
            allowing: Sequence[Rule],
            tools: ToolModel,
            steps: int,
            deadline: float,
            session: str,
        ) -> Found | Unknown | None:
            calls.append((session, steps))
            if calls.count((session, steps)) == 1 and session == "diff-newly-allowed":
                return Unknown("timeout")
            return _solver(denying, allowing, tools, steps, deadline, session)

        result = _compare(tmp_path, refunds.TOOLS, OLD_REFUNDS, NEW_REFUNDS, 2, search=search)
        assert result.overall is Overall.MORE_PERMISSIVE
        # The other direction finished every depth before the retry.
        retry = calls.index(("diff-newly-allowed", 1), 1)
        assert ("diff-newly-denied", 2) in calls[:retry]

    def test_an_unconfirmed_witness_is_unknown(self, tmp_path: Path) -> None:
        bogus = Event("x", 0, "1970-01-01T00:00:00Z", Call("b", {"n": 1}), None, _ALLOWED)

        def search(
            denying: Sequence[Rule],
            allowing: Sequence[Rule],
            tools: ToolModel,
            steps: int,
            deadline: float,
            session: str,
        ) -> Found | Unknown | None:
            return Found((bogus,))

        result = _compare(
            tmp_path, AB_TOOLS, "forbid no-a on a", "forbid no-a on a", 2, search=search
        )
        assert result.overall is Overall.INCOMPLETE
        assert "not confirmed" in (result.newly_allowed.reason or "")

    def test_the_budget_is_shared_over_directions_and_depths(self, tmp_path: Path) -> None:
        shares: list[float] = []

        def search(
            denying: Sequence[Rule],
            allowing: Sequence[Rule],
            tools: ToolModel,
            steps: int,
            deadline: float,
            session: str,
        ) -> Found | Unknown | None:
            shares.append(deadline - time.monotonic())
            return None

        compare_policies((), (), _tools(tmp_path, AB_TOOLS), depth=4, timeout_s=8.0, search=search)
        assert len(shares) == 8
        # Eight searches share 8 s: the first gets its 1 s share, not the whole budget, and the
        # time the instant searches did not use passes on, so the last gets nearly all 8 s.
        assert 0.9 < shares[0] <= 1.01
        assert shares[-1] > 7.0


_ALLOWED = Verdict(allowed=True, rule_ids=(), reason="")


class TestConfirm:
    def test_a_prefix_one_side_denies_is_not_confirmed(self) -> None:
        old = _rules("forbid no-a on a")
        new = _rules("forbid b-after-a on b when seen a")
        events = (
            Event("s", 0, "1970-01-01T00:00:00Z", Call("a", {}), {}, _ALLOWED, result_at=1),
            Event("s", 1, "1970-01-01T00:00:00Z", Call("b", {}), None, _ALLOWED),
        )
        assert confirm_divergence(old, new, events, Direction.NEWLY_ALLOWED) is None
        assert confirm_divergence(old, new, events, Direction.NEWLY_DENIED) is None

    def test_no_events_is_not_confirmed(self) -> None:
        assert confirm_divergence((), (), (), Direction.NEWLY_ALLOWED) is None


# ---- CLI ------------------------------------------------------------------------------------


@pytest.fixture
def fixture_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The issue's reproduction folder: old.dw (starter), new.dw (no session cap), tools.yaml."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "old.dw").write_text(OLD_REFUNDS + "\n")
    (tmp_path / "new.dw").write_text(NEW_REFUNDS + "\n")
    (tmp_path / "tools.yaml").write_text(refunds.TOOLS)
    return tmp_path


def _run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(["diff", *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


class TestCli:
    def test_the_fixture_reports_more_permissive(
        self, fixture_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        code, out, _ = _run(capsys, "old.dw", "new.dw", "--prove", "--depth", "2")
        assert code == 1
        assert "MORE PERMISSIVE within depth 2" in out
        assert "synthetic example in 2 calls, confirmed by both rule sets" in out
        assert "old=denied (refund-session-cap) new=allowed" in out
        assert "rule removed: refund-session-cap" in out
        assert "sha256:" in out

    def test_witnesses_replay_with_the_reported_divergence(
        self, fixture_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        stale = fixture_dir / "w" / "newly-denied.jsonl"
        stale.parent.mkdir()
        stale.write_text("stale\n")
        code, out, _ = _run(capsys, "old.dw", "new.dw", "--prove", "--depth", "2", "--out", "w")
        assert code == 1
        assert not stale.exists()
        written = fixture_dir / "w" / "newly-allowed.jsonl"
        events = read_events(written)
        assert [e.call.tool for e in events] == ["terms_response", "refund"]
        assert "replay it against OLD: greenflag replay w/ --rules old.dw" in out
        assert main(["replay", "w/", "--rules", "old.dw"]) == 1
        replayed = capsys.readouterr().out
        assert "BLOCKED newly-allowed seq=1 tool=refund" in replayed
        assert "rule=refund-session-cap" in replayed
        assert main(["replay", "w/", "--rules", "new.dw"]) == 0

    def test_the_reversed_witness_replays_too(
        self, fixture_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        code, _, _ = _run(capsys, "new.dw", "old.dw", "--prove", "--depth", "2", "--out", "w")
        assert code == 1
        assert main(["replay", "w/", "--rules", "old.dw"]) == 1
        assert "BLOCKED newly-denied seq=1" in capsys.readouterr().out
        assert main(["replay", "w/", "--rules", "new.dw"]) == 0

    def test_json_has_overall_and_directional_statuses(
        self, fixture_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        code, out, _ = _run(
            capsys, "old.dw", "new.dw", "--prove", "--depth", "2", "--format", "json"
        )
        report = json.loads(out)
        assert code == 1
        assert report["schema_version"] == 1
        assert report["status"] == "more_permissive"
        assert report["exit_code"] == 1
        allowed = report["directions"]["newly_allowed"]
        assert allowed["status"] == "found"
        assert allowed["witness"]["calls"][-1]["old"]["rule_ids"] == [CAP_RULE]
        assert allowed["witness"]["calls"][-1]["result"] is None
        assert report["directions"]["newly_denied"]["status"] == "absent"
        assert report["directions"]["newly_denied"]["completed_depth"] == 2
        assert report["rules"]["removed"] == [CAP_RULE]
        assert len(report["model"]["sha256"]) == 64

    def test_depth_one_exits_zero(
        self, fixture_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        code, out, _ = _run(capsys, "old.dw", "new.dw", "--prove", "--depth", "1")
        assert code == 0
        assert "EQUIVALENT within depth 1" in out
        assert "Not a proof beyond that." in out

    def test_a_folder_works_on_either_side(
        self, fixture_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (fixture_dir / "rules").mkdir()
        (fixture_dir / "rules" / "refunds.dw").write_text(OLD_REFUNDS + "\n")
        code, out, _ = _run(capsys, "rules/", "new.dw", "--prove", "--depth", "2")
        assert code == 1
        assert "MORE PERMISSIVE" in out

    def test_a_timeout_exits_two(
        self, fixture_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        code, out, _ = _run(capsys, "old.dw", "new.dw", "--prove", "--timeout", "0.000001")
        assert code == 2
        assert "INCOMPLETE" in out
        assert "UNKNOWN" in out

    def test_an_unsupported_construct_exits_two(
        self, fixture_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        odd = OLD_REFUNDS + '\nforbid odd on refund when call.order matches "[ab]*"\n'
        (fixture_dir / "odd.dw").write_text(odd)
        code, out, _ = _run(capsys, "old.dw", "odd.dw", "--prove", "--depth", "2")
        assert code == 2
        assert "not encodable" in out

    def test_a_failed_confirmation_exits_two_and_keeps_the_other_witness(
        self,
        fixture_dir: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        real = policydiff.confirm_divergence

        def refuse_newly_denied(
            old: Sequence[Rule], new: Sequence[Rule], events: Sequence[Event], direction: Direction
        ) -> policydiff.Witness | None:
            if direction is Direction.NEWLY_DENIED:
                return None
            return real(old, new, events, direction)

        monkeypatch.setattr(policydiff, "confirm_divergence", refuse_newly_denied)
        # Opposite changes, so both directions have a witness and one fails confirmation.
        (fixture_dir / "mixed.dw").write_text(
            NEW_REFUNDS + '\nforbid no-terms on terms_response when call.order == "x"\n'
        )
        code, out, _ = _run(
            capsys,
            "old.dw",
            "mixed.dw",
            "--prove",
            "--depth",
            "2",
            "--format",
            "json",
            "--out",
            "w",
        )
        report = json.loads(out)
        assert code == 2
        assert report["status"] == "incomplete"
        assert report["directions"]["newly_allowed"]["status"] == "found"
        assert report["directions"]["newly_denied"]["status"] == "unknown"
        assert "not confirmed" in report["directions"]["newly_denied"]["reason"]
        assert (fixture_dir / "w" / "newly-allowed.jsonl").exists()
        assert not (fixture_dir / "w" / "newly-denied.jsonl").exists()


class TestCliRefusals:
    @pytest.mark.parametrize(
        ("args", "message"),
        [
            (("--prove", "--traces", "traces"), "reads no traces"),
            (("--tools", "tools.yaml"), "need --prove"),
            (("--prove", "--depth", "0"), "depth must be 1 to 32"),
            (("--prove", "--timeout", "0"), "timeout must be a positive number"),
            (("--prove", "--tools", "missing.yaml"), "missing.yaml not found"),
        ],
    )
    def test_bad_arguments_exit_two_with_one_line(
        self,
        fixture_dir: Path,
        capsys: pytest.CaptureFixture[str],
        args: tuple[str, ...],
        message: str,
    ) -> None:
        code, out, err = _run(capsys, "old.dw", "new.dw", *args)
        assert code == 2
        assert out == ""
        assert message in err

    def test_an_unknown_format_exits_two(
        self, fixture_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit) as raised:
            main(["diff", "old.dw", "new.dw", "--prove", "--format", "xml"])
        assert raised.value.code == 2
        assert "invalid choice" in capsys.readouterr().err

    def test_an_undeclared_name_exits_two_and_writes_nothing(
        self, fixture_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (fixture_dir / "bad.dw").write_text("forbid x on unknown_tool\n")
        code, out, err = _run(capsys, "old.dw", "bad.dw", "--prove", "--out", "w")
        assert code == 2
        assert out == ""
        assert "NEW:" in err
        assert not (fixture_dir / "w").exists()
