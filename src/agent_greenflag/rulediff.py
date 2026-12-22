"""Compare two rule sets over recorded sessions: what changed, and whether calls now get through.

`compare(old_rules, new_rules, sessions)` replays every session's events in file order through
each rule set. Each engine has its own look-back: its history holds only the events that engine
allowed earlier in the same session, as in agent_greenflag.replay. Recorded verdicts are never an
input. They are ignored, and only the calls are replayed.

Direction covers every replayed call in every session. A call OLD denied and NEW allowed makes
the change more permissive, the reverse less permissive, both mixed, neither none. The report
lists only the first call per session whose allowed or denied outcome differs.

Pure: no file reads, no clock, no gate, cli, prove, learn, z3 or yaml import
(tests/test_architecture.py). Rule ids match case-insensitively, as rule_id_key does.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from agent_greenflag.engine import RuleEngine
from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.model import Call, Event, Verdict, history_at
from agent_greenflag.rules import Rule, rule_id_key

Side = Literal["old", "new"]


class Direction(StrEnum):
    MORE_PERMISSIVE = "more permissive"
    LESS_PERMISSIVE = "less permissive"
    MIXED = "mixed"
    NONE = "none"


@dataclass(frozen=True, slots=True)
class SessionDiff:
    """The first call in a session whose allowed or denied outcome differs under the two rules.

    position is the 1-based place of the event in its session. old and new are the verdicts each
    rule set gives that call. Exactly one of them is denied, so denied_side names it.
    """

    session: str
    position: int
    seq: int
    call: Call
    old: Verdict
    new: Verdict

    @property
    def denied_side(self) -> Side:
        return "old" if not self.old.allowed else "new"


@dataclass(frozen=True, slots=True)
class RuleChanges:
    """Rule ids by change kind, each tuple sorted by rule_id_key. changed names the new id."""

    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DiffReport:
    """The result of compare. sessions is sorted by session id and holds only sessions that
    differ. direction is NONE exactly when sessions is empty. sessions_replayed and
    calls_replayed count every session and every call that compare replayed, differing or not."""

    direction: Direction
    sessions: tuple[SessionDiff, ...]
    rules: RuleChanges
    sessions_replayed: int
    calls_replayed: int


def compare(
    old_rules: Sequence[Rule],
    new_rules: Sequence[Rule],
    sessions: Mapping[str, Sequence[Event]],
) -> DiffReport:
    """Diff two rule sets over the sessions. Raises ValueError on a rule id repeated in one set.

    Engine errors are not caught here: a caller that needs a message wraps the call.
    """
    old_index = _index_rules(old_rules)
    new_index = _index_rules(new_rules)
    old_engine = BuiltinEngine(old_rules)
    new_engine = BuiltinEngine(new_rules)
    more = False
    less = False
    calls = 0
    diffs: list[SessionDiff] = []
    for session in sorted(sessions):
        events = sessions[session]
        old_verdicts = _replay(events, old_engine)
        new_verdicts = _replay(events, new_engine)
        calls += len(events)
        for old_verdict, new_verdict in zip(old_verdicts, new_verdicts, strict=True):
            more = more or (not old_verdict.allowed and new_verdict.allowed)
            less = less or (old_verdict.allowed and not new_verdict.allowed)
        first = _first_difference(session, events, old_verdicts, new_verdicts)
        if first is not None:
            diffs.append(first)
    return DiffReport(
        direction=_direction(more, less),
        sessions=tuple(diffs),
        rules=_rule_changes(old_index, new_index),
        sessions_replayed=len(sessions),
        calls_replayed=calls,
    )


def _index_rules(rules: Sequence[Rule]) -> dict[str, Rule]:
    index: dict[str, Rule] = {}
    for rule in rules:
        key = rule_id_key(rule.rule_id)
        if key in index:
            raise ValueError(f"duplicate rule id {rule.rule_id!r} in one rule set")
        index[key] = rule
    return index


def _replay(events: Sequence[Event], engine: RuleEngine) -> list[Verdict]:
    """Decide each event in order. The history is this engine's own events so far, with only
    the results that had arrived by then."""
    history: list[Event] = []
    verdicts: list[Verdict] = []
    for position, event in enumerate(events):
        verdict = (
            Verdict(False, (), f"denied: {event.input_error}")
            if event.input_error
            else engine.evaluate(history_at(history, position), event.call, now=event.ts)
        )
        verdicts.append(verdict)
        history.append(dataclasses.replace(event, verdict=verdict))
    return verdicts


def _first_difference(
    session: str,
    events: Sequence[Event],
    old_verdicts: Sequence[Verdict],
    new_verdicts: Sequence[Verdict],
) -> SessionDiff | None:
    for position, (event, old, new) in enumerate(
        zip(events, old_verdicts, new_verdicts, strict=True), start=1
    ):
        if old.allowed != new.allowed:
            return SessionDiff(
                session=session,
                position=position,
                seq=event.seq,
                call=event.call,
                old=old,
                new=new,
            )
    return None


def _direction(more: bool, less: bool) -> Direction:
    if more and less:
        return Direction.MIXED
    if more:
        return Direction.MORE_PERMISSIVE
    if less:
        return Direction.LESS_PERMISSIVE
    return Direction.NONE


def _rule_changes(old: Mapping[str, Rule], new: Mapping[str, Rule]) -> RuleChanges:
    added = sorted(new.keys() - old.keys())
    removed = sorted(old.keys() - new.keys())
    changed = sorted(
        key for key in old.keys() & new.keys() if _without_line(old[key]) != _without_line(new[key])
    )
    return RuleChanges(
        added=tuple(new[key].rule_id for key in added),
        removed=tuple(old[key].rule_id for key in removed),
        changed=tuple(new[key].rule_id for key in changed),
    )


def _without_line(rule: Rule) -> Rule:
    """A rule with its source line cleared, so moving a rule within a file is not a change."""
    return dataclasses.replace(rule, line=0)
