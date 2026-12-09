"""The properties.yaml file: what must never happen, one `never:` clause per property.

Only schema_version 2 is read. Every failure raises PropertiesError with a message of the form
`<path>:<line>: <reason>`; no other exception escapes load_properties. The clause is parsed with
the rule grammar (`rules.parse_never`) at the line of its entry.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from agent_greenflag.prove.yaml_nodes import NodeReader, compose_file, shorten
from agent_greenflag.prove.yaml_nodes import line as line_of
from agent_greenflag.rules import Condition, Effect, Rule, RuleSyntaxError, parse_never
from agent_greenflag.workspace import SESSION_ID_PATTERN

_TOP_KEYS = frozenset({"schema_version", "properties"})
_ENTRY_KEYS = frozenset({"id", "text", "never"})


class PropertiesError(Exception):
    """properties.yaml cannot be loaded. The message is `<path>:<line>: <reason>`."""


@dataclass(frozen=True, slots=True)
class Property:
    """One property: `tool` is never called while `conditions` all hold. `line` is its entry."""

    id: str
    text: str
    tool: str
    conditions: tuple[Condition, ...]
    line: int


def load_properties(path: Path) -> tuple[Property, ...]:
    """Read and validate a schema_version 2 properties.yaml. Raises only PropertiesError."""
    root = compose_file(path, PropertiesError)
    return _Parser(str(path)).properties(root)


def rule_as_property(rule: Rule) -> Property:
    """Turn a forbid rule into the property "its tool is never called under its conditions".

    The prover can then check whether the rule blocks anything. Permit rules, and ids a
    property cannot carry, raise ValueError.
    """
    if rule.effect is not Effect.FORBID:
        raise ValueError(f"rule {rule.rule_id!r} is a {rule.effect} rule; only forbid rules")
    if SESSION_ID_PATTERN.fullmatch(rule.rule_id) is None:
        raise ValueError(f"rule id {shorten(rule.rule_id)!r} is not a valid property id")
    text = rule.say or f"Rule {rule.rule_id} blocks {rule.tool}."
    return Property(rule.rule_id, text, rule.tool, rule.conditions, rule.line)


class _Parser(NodeReader):
    def __init__(self, source: str) -> None:
        super().__init__(source, PropertiesError)

    def properties(self, root: yaml.Node) -> tuple[Property, ...]:
        top = self.mapping(root, "the top level")
        self.check_version(top, root)
        self.known_keys(top, _TOP_KEYS, "top level")
        list_node = top.get("properties")
        if list_node is None:
            raise self.fail(line_of(root), "missing 'properties'")
        found: list[Property] = []
        seen: dict[str, int] = {}
        for item in self.sequence(list_node, "properties"):
            prop = self._entry(item)
            key = prop.id.casefold()
            if key in seen:
                raise self.fail(
                    prop.line, f"duplicate property id {prop.id!r} (first at line {seen[key]})"
                )
            seen[key] = prop.line
            found.append(prop)
        return tuple(found)

    def _entry(self, node: yaml.Node) -> Property:
        body = self.mapping(node, "a property")
        self.known_keys(body, _ENTRY_KEYS, "property")
        entry_line = line_of(node)
        for key in ("id", "text", "never"):
            if key not in body:
                raise self.fail(entry_line, f"property is missing {key!r}")
        id_node = body["id"]
        prop_id = self.text(id_node, "property id")
        if SESSION_ID_PATTERN.fullmatch(prop_id) is None:
            raise self.fail(line_of(id_node), f"bad property id {shorten(prop_id)!r}")
        text = self.text(body["text"], "property text")
        if not text.strip():
            raise self.fail(line_of(body["text"]), "property text must not be empty")
        never_node = body["never"]
        clause = self.text(never_node, "never")
        try:
            tool, conditions = parse_never(clause, self._source, line_of(never_node))
        except RuleSyntaxError as err:
            raise PropertiesError(str(err)) from err
        return Property(prop_id, text, tool, conditions, entry_line)
