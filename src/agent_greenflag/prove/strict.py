"""Opt-in model validation without loading the solver.

    from agent_greenflag.gate import SessionGate
    from agent_greenflag.prove.strict import load_strict
    engine = load_strict("rules/", "tools.yaml")
    gate = SessionGate(engine, traces="strict-traces")

Use greenflag hook --strict tools.yaml on both pre and post callbacks, or
greenflag serve --strict tools.yaml -- COMMAND. Without --strict the tool model
is not enforced. Use a fresh session when switching configurations. Compare
greenflag check --identity with the identity stamped on decisions.

All declared fields are required. Extra arguments are refused. Unmodeled result
fields are ignored by the validator: rule references are checked at load time.
Invalid outputs are recorded without their payload. No external action is reversed.
"""

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from agent_greenflag.engine.builtin import AMBIGUOUS, BuiltinEngine, fact_holds, lookup
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.prove.tool_model import FieldType, ToolModel, check_references, load_tools
from agent_greenflag.rules import Rule
from agent_greenflag.workspace import load_rule_set


def _digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def identity(rules: Sequence[Rule], tools: ToolModel) -> str:
    policy = _digest([asdict(r) for r in rules])
    model = _digest(
        {
            t.name: [dict(t.args), dict(t.result), [asdict(f) for f in t.ensures]]
            for t in tools.tools
        }
    )
    return f"policy={policy} model={model}"


def _typed(value: object, kind: FieldType) -> bool:
    match kind:
        case FieldType.INTEGER:
            return type(value) is int
        case FieldType.NUMBER:
            return type(value) is int or (type(value) is float and math.isfinite(value))
        case FieldType.BOOLEAN:
            return type(value) is bool
        case FieldType.STRING:
            return type(value) is str


def _fields(source: str, fields: Mapping[str, FieldType], values: object) -> str | None:
    if not fields and source == "result":
        return None
    if not isinstance(values, Mapping):
        return f"{source} must be an object"
    for name, kind in fields.items():
        value = lookup(values, name)
        if value is AMBIGUOUS:
            return f"ambiguous {source}.{name}"
        if not _typed(value, kind):
            return f"{source}.{name} must be {kind.value}"
    if source == "call":
        return _extra(fields, values)
    return None


def _extra(
    fields: Mapping[str, FieldType], values: Mapping[object, object], prefix: str = ""
) -> str | None:
    for key, value in values.items():
        if not isinstance(key, str):
            return "non-string argument name"
        name = prefix + key
        if name in fields:
            continue
        if (
            not isinstance(value, Mapping)
            or not value
            or not any(k.startswith(name + ".") for k in fields)
        ):
            return f"undeclared argument {name!r}"
        error = _extra(fields, value, name + ".")
        if error:
            return error
    return None


class StrictEngine(BuiltinEngine):
    def __init__(self, rules: Sequence[Rule], tools: ToolModel) -> None:
        super().__init__(rules)
        self._tools = tools
        self.identity = identity(rules, tools)

    def input_error(self, call: Call) -> str | None:
        spec = self._tools.lookup(call.tool)
        if spec is None:
            return f"unmodeled tool {call.tool!r}"
        return _fields("call", spec.args, call.args)

    def result_error(self, call: Call, result: object) -> str | None:
        spec = self._tools.lookup(call.tool)
        if spec is None:
            return "unmodeled result"
        problem = _fields("result", spec.result, result)
        if problem:
            return problem
        for fact in spec.ensures:
            if not fact_holds(fact, call, result):
                return f"ensures failed for result.{fact.field.name}"
        return None

    def evaluate(self, history: Sequence[Event], call: Call, *, now: str | None = None) -> Verdict:
        problem = self.input_error(call)
        if problem:
            return Verdict(False, (), f"denied: {problem}")
        for event in history:
            if not event.verdict.allowed:
                continue
            if event.identity != self.identity or self.input_error(event.call):
                return Verdict(False, (), "denied: incompatible strict history")
            if event.completed and event.validation not in ("valid", "invalid"):
                return Verdict(False, (), "denied: unvalidated historical result")
            if event.validation == "valid" and event.outcome != "succeeded":
                return Verdict(False, (), "denied: inconsistent historical outcome")
            if (
                event.completed
                and event.validation == "valid"
                and self.result_error(event.call, event.result)
            ):
                return Verdict(False, (), "denied: invalid historical result")
        return super().evaluate(history, call, now=now)


def load_strict(rules: str | Path, tools: str | Path) -> StrictEngine:
    """Load the same model and check the same rule references as check."""
    parsed = load_rule_set(Path(rules))
    model = load_tools(Path(tools))
    check_references(model, parsed, (), Path(rules), Path(tools))
    return StrictEngine(parsed, model)
