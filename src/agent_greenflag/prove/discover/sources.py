"""Turn each source into tools: shared collection, JSON Schema files and saved MCP tools/list.

Collector is the one place a tool enters the model: it checks the tool name, refuses duplicates and
maps argument and result schemas through schema.Mapper, so every source reports losses the same
way. OpenAPI (openapi.py) and live MCP (mcp_client.py) use it too.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from agent_greenflag.prove.discover import diagnostics as kinds
from agent_greenflag.prove.discover.diagnostics import Diagnostic, DiscoverError
from agent_greenflag.prove.discover.schema import Document, Mapper
from agent_greenflag.prove.discover.source_io import JsonValue, pointer, read_json
from agent_greenflag.prove.tool_model import FieldType

_TOOL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")


@dataclass(frozen=True, slots=True)
class GeneratedTool:
    name: str
    args: Mapping[str, FieldType]
    result: Mapping[str, FieldType]


@dataclass(slots=True)
class Collector:
    """Tools found so far, plus every diagnostic. Tools are sorted by name when read."""

    found: list[Diagnostic] = field(default_factory=list)
    _tools: dict[str, GeneratedTool] = field(default_factory=dict)
    _first_seen: dict[str, str] = field(default_factory=dict)

    @property
    def tools(self) -> tuple[GeneratedTool, ...]:
        return tuple(self._tools[name] for name in sorted(self._tools))

    def claim(self, name: str, location: str) -> Mapper | None:
        """Start a tool. None when it cannot be modeled (bad or repeated name, already reported)."""
        if name in self._first_seen:
            first = self._first_seen[name]
            message = f"tool {name!r} appears again (first at {first})"
            self.found.append(Diagnostic(kinds.DUPLICATE_TOOL, name, location, message))
            return None
        self._first_seen[name] = location
        if not _TOOL_NAME.fullmatch(name):
            message = f"tool name {name!r} is not letters, digits, _ and - (64 at most)"
            self.found.append(Diagnostic(kinds.TOOL_NAME, name, location, message))
            return None
        return Mapper(name, self.found)

    def add(
        self, name: str, args: Mapping[str, FieldType], result: Mapping[str, FieldType]
    ) -> None:
        self._tools[name] = GeneratedTool(name, dict(args), dict(result))

    def invalid(self, tool: str, location: str, message: str) -> None:
        self.found.append(Diagnostic(kinds.INVALID, tool, location, message))


def from_json_schema(path: Path) -> Collector:
    """One JSON Schema file (the tool is the file name's stem), or every *.json in a folder."""
    collector = Collector()
    if path.is_dir() and not path.is_symlink():
        files = sorted(child for child in path.iterdir() if child.suffix == ".json")
        if not files:
            raise DiscoverError(f"{path}: no .json files in this folder")
    else:
        files = [path]
    for file in files:
        name = file.stem
        mapper = collector.claim(name, f"{file}#")
        if mapper is None:
            continue
        document = Document(str(file), "", read_json(file))
        args = mapper.object_fields(document, document.data, "")
        if args is None:
            collector.invalid(name, f"{file}#", "the schema is not an object schema")
            continue
        collector.add(name, args, {})
    return collector


def from_mcp_tools(path: Path) -> Collector:
    """A saved tools/list answer: one result, one JSON-RPC response, or a list of either (pages)."""
    data = read_json(path)
    collector = Collector()
    pages: list[tuple[str, JsonValue]]
    if isinstance(data, list):
        pages = [(pointer(index), page) for index, page in enumerate(data)]
        if not pages:
            raise DiscoverError(f"{path}: the list of pages is empty")
    else:
        pages = [("", data)]
    for index, (at, page) in enumerate(pages):
        is_last = index == len(pages) - 1
        add_mcp_page(collector, str(path), at, page, is_last=is_last)
    return collector


def add_mcp_page(
    collector: Collector, file: str, at: str, page: JsonValue, *, is_last: bool
) -> None:
    """Add the tools of one tools/list page. A JSON-RPC envelope is unwrapped first."""
    if isinstance(page, Mapping) and "jsonrpc" in page:
        if "error" in page:
            raise DiscoverError(f"{file}#{at}: the saved answer is a JSON-RPC error")
        page = page.get("result")
        at += "/result"
    if not isinstance(page, Mapping) or not isinstance(page.get("tools"), list):
        raise DiscoverError(f"{file}#{at}: expected a tools/list result with a 'tools' list")
    cursor = page.get("nextCursor")
    if is_last and cursor is not None:
        raise DiscoverError(
            f"{file}#{at}: the last saved page has a nextCursor, so tools are missing; "
            "save every page as a JSON list"
        )
    for index, tool in enumerate(page["tools"]):
        tool_at = f"{at}/tools/{index}"
        add_mcp_tool(collector, file, tool_at, tool)


def add_mcp_tool(collector: Collector, file: str, at: str, tool: JsonValue) -> None:
    location = f"{file}#{at}"
    if not isinstance(tool, Mapping) or not isinstance(tool.get("name"), str):
        collector.invalid("", location, "a tool must be an object with a string 'name'")
        return
    name = tool["name"]
    input_schema = tool.get("inputSchema")
    if not isinstance(input_schema, Mapping):
        collector.invalid(name, location, "the tool has no inputSchema object")
        return
    mapper = collector.claim(name, location)
    if mapper is None:
        return
    args_doc = Document(file, at + "/inputSchema", input_schema)
    args = mapper.object_fields(args_doc, input_schema, "")
    if args is None:
        collector.invalid(name, args_doc.location(""), "inputSchema is not an object schema")
        return
    result: dict[str, FieldType] = {}
    output_schema = tool.get("outputSchema")
    if output_schema is not None:
        result_doc = Document(file, at + "/outputSchema", output_schema)
        mapped = mapper.object_fields(result_doc, output_schema, "")
        if mapped is None:
            collector.invalid(name, result_doc.location(""), "outputSchema is not an object schema")
            return
        result = mapped
    collector.add(name, args, result)
