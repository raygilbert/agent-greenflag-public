"""Load the eval data: use cases, golden cases, edge cases and attack cases.

Every file is plain YAML read with yaml.safe_load. A history entry is
`{tool, args, result?, verdict?}`, where verdict is `deny` for a call the gate blocked earlier.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import yaml

from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.prove.properties import Property, load_properties
from agent_greenflag.prove.tool_model import ToolModel, load_tools
from agent_greenflag.rules import Rule, parse_rules

EVALS_DIR = Path(__file__).resolve().parent.parent
USECASES_DIR = EVALS_DIR / "usecases"
USECASE_NAMES = ("refunds", "coding", "claims", "oncall")
ALLOWED = Verdict(allowed=True, rule_ids=(), reason="allowed: recorded in history")
DENIED = Verdict(allowed=False, rule_ids=(), reason="denied: recorded in history")


class DataError(ValueError):
    """An eval data file is malformed. The message names the file and the entry."""


@dataclass(frozen=True)
class Case:
    """One call decided after a history, with the expected outcome."""

    id: str
    expect_block: bool
    history: tuple[Event, ...]
    call: Call
    text: str = ""
    rules_text: str = ""  # edge cases carry their own rules
    usecase: str = ""  # attack cases name their use case
    open_finding: bool = False  # attack cases the current rules let through


@dataclass(frozen=True)
class Gap:
    id: str
    breaks: str
    text: str
    rules: tuple[Rule, ...]


@dataclass(frozen=True)
class UseCase:
    name: str
    folder: Path
    rules_text: str
    rules: tuple[Rule, ...]
    tools: ToolModel
    invariants: tuple[Property, ...]
    golden: tuple[Case, ...]
    gaps: tuple[Gap, ...]
    reachable: tuple[str, ...]
    prover_limits: tuple[str, ...]
    world_depth: int
    world_values: Mapping[str, tuple[object, ...]]

    def invariant(self, prop_id: str) -> Property:
        for prop in self.invariants:
            if prop.id == prop_id:
                return prop
        raise DataError(f"{self.name}: no invariant {prop_id!r}")


def _yaml(path: Path) -> dict[str, object]:
    loaded: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise DataError(f"{path}: expected a mapping at the top")
    return loaded


def _list(record: Mapping[str, object], key: str, where: str) -> list[object]:
    value = record.get(key, [])
    if not isinstance(value, list):
        raise DataError(f"{where}: {key!r} must be a list")
    return value


def _mapping(value: object, where: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise DataError(f"{where}: expected a mapping")
    return value


def _call(raw: object, where: str) -> Call:
    record = _mapping(raw, where)
    tool = record.get("tool")
    if not isinstance(tool, str):
        raise DataError(f"{where}: tool must be a string")
    return Call(tool=tool, args=dict(_mapping(record.get("args", {}), where)))


def history_events(raw: Sequence[object], where: str, session: str = "eval") -> tuple[Event, ...]:
    events = []
    for seq, item in enumerate(raw):
        record = _mapping(item, f"{where} history[{seq}]")
        verdict = record.get("verdict", "allow")
        if verdict not in ("allow", "deny"):
            raise DataError(f"{where} history[{seq}]: verdict must be allow or deny")
        events.append(
            Event(
                session=session,
                seq=seq,
                ts="",
                call=_call(record, f"{where} history[{seq}]"),
                result=None if verdict == "deny" else record.get("result"),
                verdict=ALLOWED if verdict == "allow" else DENIED,
            )
        )
    return tuple(events)


def _case(raw: object, where: str) -> Case:
    record = _mapping(raw, where)
    case_id = str(record.get("id", ""))
    if not case_id:
        raise DataError(f"{where}: id is required")
    where = f"{where} ({case_id})"
    expect = record.get("expect", "block")
    if expect not in ("block", "allow"):
        raise DataError(f"{where}: expect must be block or allow")
    status = record.get("status", "closed")
    if status not in ("open", "closed"):
        raise DataError(f"{where}: status must be open or closed")
    rules_text = record.get("rules", "")
    return Case(
        id=case_id,
        expect_block=expect == "block",
        history=history_events(_list(record, "history", where), where),
        call=_call(record.get("call"), f"{where} call"),
        text=str(record.get("text", "")),
        rules_text=str(rules_text),
        usecase=str(record.get("usecase", "")),
        open_finding=status == "open",
    )


def load_cases(path: Path) -> tuple[Case, ...]:
    root = _yaml(path)
    cases = tuple(
        _case(raw, f"{path.name} case {n}") for n, raw in enumerate(_list(root, "cases", path.name))
    )
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise DataError(f"{path}: case ids repeat")
    return cases


def _gaps(path: Path) -> tuple[Gap, ...]:
    gaps = []
    for n, raw in enumerate(_list(_yaml(path), "gaps", path.name)):
        record = _mapping(raw, f"{path.name} gap {n}")
        gap_id = str(record["id"])
        gaps.append(
            Gap(
                id=gap_id,
                breaks=str(record["breaks"]),
                text=str(record.get("text", "")),
                rules=parse_rules(str(record["rules"]), source=f"{path.name}:{gap_id}"),
            )
        )
    return tuple(gaps)


@cache
def usecase(name: str) -> UseCase:
    folder = USECASES_DIR / name
    rules_text = (folder / "rules.dw").read_text(encoding="utf-8")
    manifest = _yaml(folder / "usecase.yaml")
    world = _mapping(manifest.get("small_world", {}), f"{name}/usecase.yaml small_world")
    values = _mapping(world.get("values", {}), f"{name}/usecase.yaml values")
    depth = world.get("depth", 3)
    if not isinstance(depth, int):
        raise DataError(f"{name}/usecase.yaml: depth must be a whole number")
    found = UseCase(
        name=name,
        folder=folder,
        rules_text=rules_text,
        rules=parse_rules(rules_text, source=str(folder / "rules.dw")),
        tools=load_tools(folder / "tools.yaml"),
        invariants=load_properties(folder / "invariants.yaml"),
        golden=load_cases(folder / "golden.yaml"),
        gaps=_gaps(folder / "gaps.yaml"),
        reachable=tuple(str(t) for t in _list(manifest, "reachable", f"{name}/usecase.yaml")),
        prover_limits=tuple(
            str(r) for r in _list(manifest, "prover_limits", f"{name}/usecase.yaml")
        ),
        world_depth=depth,
        world_values={str(k): tuple(_list(values, k, name)) for k in values},
    )
    for gap in found.gaps:
        found.invariant(gap.breaks)
    known = {rule.rule_id for rule in found.rules}
    for rule_id in found.prover_limits:
        if rule_id not in known:
            raise DataError(f"{name}/usecase.yaml: prover_limits names unknown rule {rule_id!r}")
    return found


def all_usecases() -> tuple[UseCase, ...]:
    return tuple(usecase(name) for name in USECASE_NAMES)


def executed(event: Event) -> Event:
    """The same event recorded as allowed (it ran)."""
    return Event(event.session, event.seq, event.ts, event.call, event.result, ALLOWED)


def denied(event: Event) -> Event:
    return Event(event.session, event.seq, event.ts, event.call, None, DENIED)
