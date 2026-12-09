"""Shared YAML reading for the prove files (tools.yaml, properties.yaml).

The YAML is composed into nodes (never constructed into Python objects), so aliases cost nothing
and every error can name the line of the node at fault. Each loader passes its own error class;
every failure is raised as that class with a message of the form `<path>:<line>: <reason>`.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import yaml

from agent_greenflag.workspace import SymlinkError, UnreadableFileError, open_regular_file

MAX_FILE_BYTES = 1024 * 1024
V1_MESSAGE = (
    "schema_version 1 is no longer read. "
    'Set schema_version: 2 (see README, "properties.yaml and tools.yaml"), '
    "or run 'greenflag init <example>' in a new folder."
)

STR_TAG = "tag:yaml.org,2002:str"
INT_TAG = "tag:yaml.org,2002:int"


def line(node: yaml.Node) -> int:
    """The 1-based line a node starts on."""
    return int(node.start_mark.line) + 1


def shorten(text: str, limit: int = 40) -> str:
    return text if len(text) <= limit else text[:limit] + "..."


def compose_file(path: Path, error: type[Exception]) -> yaml.Node:
    """Read path safely and compose it into a node tree. Raises only `error`."""
    try:
        root = yaml.compose(_read_text(path, error), Loader=yaml.SafeLoader)
    except RecursionError as err:
        raise error(f"{path}:1: nesting too deep") from err
    except yaml.YAMLError as err:
        raise error(f"{path}:{_error_line(err)}: invalid YAML: {_brief(err)}") from err
    if root is None:
        raise error(f"{path}:1: empty file")
    return root


def _read_text(path: Path, error: type[Exception]) -> str:
    try:
        data = open_regular_file(path, MAX_FILE_BYTES)
    except SymlinkError as err:
        raise error(f"{path}:1: refusing symlink") from err
    except UnreadableFileError as err:
        raise error(f"{path}:1: {err.reason}") from err
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as err:
        raise error(f"{path}:1: file is not valid UTF-8") from err


def _error_line(err: BaseException) -> int:
    mark = getattr(err, "problem_mark", None)
    mark_line = getattr(mark, "line", None)
    return mark_line + 1 if isinstance(mark_line, int) else 1


def _brief(err: BaseException) -> str:
    problem = getattr(err, "problem", None)
    if isinstance(problem, str):
        return problem
    return type(err).__name__


class NodeReader:
    """Typed access to composed nodes; every complaint is an `error` naming source and line."""

    def __init__(self, source: str, error: type[Exception]) -> None:
        self._source = source
        self._error = error

    def fail(self, at: int, reason: str) -> Exception:
        return self._error(f"{self._source}:{at}: {reason}")

    def check_version(self, top: dict[str, yaml.Node], root: yaml.Node) -> None:
        """Accept schema_version 2; refuse 1 with the guidance message and anything else."""
        node = top.get("schema_version")
        if node is None:
            raise self.fail(line(root), "missing schema_version, expected 2")
        value = node.value if isinstance(node, yaml.ScalarNode) else "?"
        if isinstance(node, yaml.ScalarNode) and node.tag == INT_TAG and value == "1":
            raise self.fail(line(node), V1_MESSAGE)
        if isinstance(node, yaml.ScalarNode) and node.tag == INT_TAG and value == "2":
            return
        if isinstance(node, yaml.ScalarNode) and node.tag != INT_TAG:
            raise self.fail(line(node), "schema_version must be the integer 2")
        raise self.fail(line(node), f"unsupported schema_version {shorten(str(value))}")

    def mapping(self, node: yaml.Node, what: str) -> dict[str, yaml.Node]:
        entries: dict[str, yaml.Node] = {}
        for key, value in self.pairs(node, what):
            text = self.text(key, "key")
            if text in entries:
                raise self.fail(line(key), f"duplicate key {shorten(text)!r}")
            entries[text] = value
        return entries

    def pairs(self, node: yaml.Node, what: str) -> list[tuple[yaml.Node, yaml.Node]]:
        if not isinstance(node, yaml.MappingNode):
            raise self.fail(line(node), f"{what} must be a mapping")
        return list(node.value)

    def sequence(self, node: yaml.Node, what: str) -> list[yaml.Node]:
        if not isinstance(node, yaml.SequenceNode):
            raise self.fail(line(node), f"{what} must be a list")
        return list(node.value)

    def text(self, node: yaml.Node, what: str) -> str:
        if not isinstance(node, yaml.ScalarNode) or node.tag != STR_TAG:
            raise self.fail(line(node), f"{what} must be a string")
        return str(node.value)

    def known_keys(self, body: Mapping[str, yaml.Node], allowed: frozenset[str], what: str) -> None:
        for key, node in body.items():
            if key not in allowed:
                raise self.fail(line(node), f"unknown key {shorten(key)!r} in {what}")
