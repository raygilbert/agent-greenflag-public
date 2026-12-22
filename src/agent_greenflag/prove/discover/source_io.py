"""Strict reading of local source files: JSON, or JSON or YAML for OpenAPI.

Both refuse duplicate keys, so a schema never silently loses a definition. Files are read with the
workspace's safe opener (no symlinks, no FIFOs, bounded size).
"""

from __future__ import annotations

import datetime
import json
from collections.abc import Mapping
from pathlib import Path

import yaml

from agent_greenflag.prove.discover.diagnostics import DiscoverError
from agent_greenflag.workspace import SymlinkError, UnreadableFileError, open_regular_file

MAX_SOURCE_BYTES = 16 * 1024 * 1024

JsonValue = object


def read_text(path: Path) -> str:
    try:
        data = open_regular_file(path, MAX_SOURCE_BYTES)
    except SymlinkError as err:
        raise DiscoverError(f"{path}: refusing symlink") from err
    except UnreadableFileError as err:
        raise DiscoverError(f"{path}: {err.reason}") from err
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as err:
        raise DiscoverError(f"{path}: file is not valid UTF-8") from err


def parse_json(text: str, where: str) -> JsonValue:
    """Parse JSON text, refusing duplicate keys and NaN or Infinity. Raises DiscoverError."""
    try:
        return json.loads(text, object_pairs_hook=_unique_pairs, parse_constant=_no_constant)
    except _DuplicateKeyError as err:
        raise DiscoverError(f"{where}: invalid JSON: duplicate key {err.key!r}") from err
    except ValueError as err:
        raise DiscoverError(f"{where}: invalid JSON: {err}") from err
    except RecursionError as err:
        raise DiscoverError(f"{where}: invalid JSON: nesting too deep") from err


def read_json(path: Path) -> JsonValue:
    return parse_json(read_text(path), str(path))


def read_json_or_yaml(path: Path) -> JsonValue:
    """A .json file as JSON; anything else as YAML (a JSON document is also YAML)."""
    text = read_text(path)
    if path.suffix.lower() == ".json":
        return parse_json(text, str(path))
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as err:
        raise DiscoverError(f"{path}: invalid YAML: {err}") from err
    except RecursionError as err:
        raise DiscoverError(f"{path}: invalid YAML: nesting too deep") from err
    if root is None:
        raise DiscoverError(f"{path}: empty file")
    return _YamlData(str(path)).value(root, frozenset())


class _DuplicateKeyError(ValueError):
    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def _unique_pairs(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    found: dict[str, JsonValue] = {}
    for key, value in pairs:
        if key in found:
            raise _DuplicateKeyError(key)
        found[key] = value
    return found


def _no_constant(name: str) -> JsonValue:
    raise ValueError(f"{name} is not valid JSON")


class _YamlData:
    """Turns composed YAML nodes into JSON-like data, refusing duplicate and non-scalar keys."""

    def __init__(self, source: str) -> None:
        self._source = source
        self._constructor = yaml.SafeLoader("")

    def value(self, node: yaml.Node, active: frozenset[int]) -> JsonValue:
        if id(node) in active:
            raise self._fail(node, "an alias refers to itself")
        if isinstance(node, yaml.MappingNode):
            inner = active | {id(node)}
            result: dict[str, JsonValue] = {}
            for key_node, value_node in node.value:
                if not isinstance(key_node, yaml.ScalarNode) or key_node.value == "<<":
                    raise self._fail(key_node, "keys must be plain scalars")
                key = str(key_node.value)
                if key in result:
                    raise self._fail(key_node, f"duplicate key {key!r}")
                result[key] = self.value(value_node, inner)
            return result
        if isinstance(node, yaml.SequenceNode):
            inner = active | {id(node)}
            return [self.value(item, inner) for item in node.value]
        assert isinstance(node, yaml.ScalarNode)
        scalar: object = self._constructor.construct_object(node)
        if isinstance(scalar, datetime.date):
            return scalar.isoformat()
        if isinstance(scalar, bytes):
            raise self._fail(node, "binary values are not supported")
        return scalar

    def _fail(self, node: yaml.Node, reason: str) -> DiscoverError:
        return DiscoverError(f"{self._source}:{node.start_mark.line + 1}: invalid YAML: {reason}")


def pointer(*parts: str | int) -> str:
    """A JSON pointer for parts, escaping ~ and / as RFC 6901 says."""
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in parts)


def is_object(value: JsonValue) -> bool:
    return isinstance(value, Mapping)
