"""OpenAPI 3.0 and 3.1 (local JSON or YAML) as tools: one tool per operation with an operationId.

- Tool name: the operationId. An operation without one is omitted and reported; a repeated one is
  refused.
- Arguments: path and query parameters (path ones are always required), then the properties of
  a JSON request body. A parameter and a body property with the same name are refused, since the
  model would merge two inputs into one field. Header and cookie parameters, a parameter given by
  `content`, and a body with no JSON media type are omitted and reported.
- Result: the JSON schema of the one success (2XX or a 2xx code) response that has one. None is
  no result; more than one is reported and the result is omitted.
- `$ref` is followed inside the document only, with cycle detection.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from agent_greenflag.prove.discover import diagnostics as kinds
from agent_greenflag.prove.discover.diagnostics import Diagnostic, DiscoverError
from agent_greenflag.prove.discover.schema import Document, Mapper
from agent_greenflag.prove.discover.source_io import JsonValue, pointer, read_json_or_yaml
from agent_greenflag.prove.discover.sources import Collector
from agent_greenflag.prove.tool_model import FieldType

METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
_ARG_PLACES = frozenset({"path", "query"})


def from_openapi(path: Path) -> Collector:
    data = read_json_or_yaml(path)
    if not isinstance(data, Mapping):
        raise DiscoverError(f"{path}: an OpenAPI document must be an object")
    version = data.get("openapi")
    if not isinstance(version, str) or not version.startswith(("3.0.", "3.1.")):
        raise DiscoverError(f"{path}: only OpenAPI 3.0 and 3.1 are read (openapi: {version!r})")
    paths = data.get("paths", {})
    if not isinstance(paths, Mapping):
        raise DiscoverError(f"{path}#/paths: paths must be an object")
    document = Document(str(path), "", data)
    collector = Collector()
    for route in sorted(paths):
        item_at = pointer("paths", route)
        item = _deref_local(document, paths[route])
        if not isinstance(item, Mapping):
            collector.invalid("", document.location(item_at), "a path item must be an object")
            continue
        for method in METHODS:
            if method in item:
                _Operation(collector, document, route, method, item).add()
    return collector


class _Operation:
    def __init__(
        self,
        collector: Collector,
        document: Document,
        route: str,
        method: str,
        item: Mapping[str, JsonValue],
    ) -> None:
        self._collector = collector
        self._document = document
        self._item = item
        self._label = f"{method.upper()} {route}"
        self._at = pointer("paths", route, method)
        self._operation = item[method]

    def add(self) -> None:
        operation = self._operation
        location = self._document.location(self._at)
        if not isinstance(operation, Mapping):
            self._collector.invalid("", location, f"{self._label}: operation is not an object")
            return
        operation_id = operation.get("operationId")
        if not isinstance(operation_id, str) or not operation_id:
            self._collector.found.append(
                Diagnostic(kinds.MISSING_OPERATION_ID, "", location, f"{self._label}")
            )
            return
        mapper = self._collector.claim(operation_id, location)
        if mapper is None:
            return
        self._name = operation_id
        args: dict[str, FieldType] = {}
        origins: dict[str, str] = {}
        self._parameters(mapper, operation, args, origins)
        self._body(mapper, operation, args, origins)
        if self._refused:
            return
        result = self._result(mapper, operation)
        self._collector.add(operation_id, args, result)

    _refused = False
    _name = ""

    def _note(self, kind: kinds.Kind, at: str, message: str) -> None:
        location = self._document.location(at)
        self._collector.found.append(Diagnostic(kind, self._name, location, message))
        if kind.severity is kinds.Severity.FATAL:
            self._refused = True

    def _parameters(
        self,
        mapper: Mapper,
        operation: Mapping[str, JsonValue],
        args: dict[str, FieldType],
        origins: dict[str, str],
    ) -> None:
        merged: dict[tuple[str, str], tuple[str, Mapping[str, JsonValue]]] = {}
        route_at = self._at.rsplit("/", 1)[0]
        for owner_at, owner in ((route_at, self._item), (self._at, operation)):
            listed = owner.get("parameters", [])
            if not isinstance(listed, list):
                self._note(kinds.INVALID, owner_at + "/parameters", "parameters is not a list")
                continue
            for index, raw in enumerate(listed):
                at = f"{owner_at}/parameters/{index}"
                parameter = _deref_local(self._document, raw)
                if not isinstance(parameter, Mapping):
                    self._note(kinds.INVALID, at, "a parameter must resolve to an object")
                    continue
                name, place = parameter.get("name"), parameter.get("in")
                if not isinstance(name, str) or not isinstance(place, str):
                    self._note(kinds.INVALID, at, "a parameter needs a string 'name' and 'in'")
                    continue
                merged[(place, name)] = (at, parameter)
        for (place, name), (at, parameter) in sorted(merged.items(), key=lambda e: e[0][1]):
            if place not in _ARG_PLACES:
                self._note(kinds.UNSUPPORTED_PARAMETER, at, f"{place} parameter {name!r}")
                continue
            if "schema" not in parameter:
                self._note(
                    kinds.UNSUPPORTED_PARAMETER, at, f"{place} parameter {name!r} has no schema"
                )
                continue
            wrapper = {
                "type": "object",
                "properties": {name: parameter["schema"]},
                "required": [name] if place == "path" or parameter.get("required") is True else [],
            }
            shown_as = (pointer("properties", name), at + "/schema")
            overlay = Document(self._document.file, "", self._document.data, shown_as)
            fields = mapper.object_fields(overlay, wrapper, "") or {}
            self._merge(fields, args, origins, at, f"{place} parameter")

    def _body(
        self,
        mapper: Mapper,
        operation: Mapping[str, JsonValue],
        args: dict[str, FieldType],
        origins: dict[str, str],
    ) -> None:
        if "requestBody" not in operation:
            return
        at = self._at + "/requestBody"
        body = _deref_local(self._document, operation["requestBody"])
        if not isinstance(body, Mapping) or not isinstance(body.get("content"), Mapping):
            self._note(kinds.INVALID, at, "requestBody needs a content object")
            return
        content = body["content"]
        media = _json_media(content)
        if media is None:
            types = ", ".join(sorted(content))
            self._note(kinds.UNSUPPORTED_CONTENT, at, f"request body is {types}, not JSON")
            return
        entry = content[media]
        schema_at = at + pointer("content", media, "schema")
        if not isinstance(entry, Mapping) or "schema" not in entry:
            self._note(kinds.UNSUPPORTED_CONTENT, at, f"request body {media} has no schema")
            return
        fields = mapper.object_fields(
            self._document, entry["schema"], schema_at, required=body.get("required") is True
        )
        if fields is None:
            self._note(kinds.UNSUPPORTED_CONTENT, schema_at, "request body is not a JSON object")
            return
        if body.get("required") is not True and fields:
            self._note(kinds.OPTIONAL, at, "the request body is optional, so every body field is")
        self._merge(fields, args, origins, schema_at, "body property")

    def _merge(
        self,
        fields: Mapping[str, FieldType],
        args: dict[str, FieldType],
        origins: dict[str, str],
        at: str,
        what: str,
    ) -> None:
        for name, kind in fields.items():
            clash = next(
                (
                    o
                    for o in args
                    if o == name or name.startswith(o + ".") or o.startswith(name + ".")
                ),
                None,
            )
            if clash is not None:
                message = f"{what} {name!r} collides with {origins[clash]} {clash!r}"
                self._note(kinds.NAME_COLLISION, at, message)
                continue
            args[name] = kind
            origins[name] = what

    def _result(self, mapper: Mapper, operation: Mapping[str, JsonValue]) -> dict[str, FieldType]:
        responses = operation.get("responses", {})
        if not isinstance(responses, Mapping):
            self._note(kinds.INVALID, self._at + "/responses", "responses is not an object")
            return {}
        candidates: list[tuple[str, str, JsonValue]] = []
        other: list[str] = []
        for code in sorted(responses):
            if not (
                code.upper() == "2XX"
                or (len(code) == 3 and code.startswith("2") and code.isdigit())
            ):
                continue
            at = self._at + pointer("responses", code)
            response = _deref_local(self._document, responses[code])
            content = response.get("content") if isinstance(response, Mapping) else None
            if not isinstance(content, Mapping) or not content:
                continue
            media = _json_media(content)
            entry = content.get(media) if media is not None else None
            if not isinstance(entry, Mapping) or "schema" not in entry:
                other.append(code)
                continue
            candidates.append(
                (code, at + pointer("content", media or "", "schema"), entry["schema"])
            )
        if len(candidates) > 1:
            codes = ", ".join(code for code, _, _ in candidates)
            self._note(kinds.AMBIGUOUS_SUCCESS, self._at + "/responses", f"responses {codes}")
            return {}
        if not candidates:
            if other:
                message = f"success response {', '.join(other)} has no JSON schema"
                self._note(kinds.UNSUPPORTED_CONTENT, self._at + "/responses", message)
            return {}
        _, at, schema = candidates[0]
        fields = mapper.object_fields(self._document, schema, at)
        if fields is None:
            self._note(kinds.RESULT_NOT_OBJECT, at, "the success response is not a JSON object")
            return {}
        return fields


def _json_media(content: Mapping[str, JsonValue]) -> str | None:
    """The JSON media type of a content map: application/json first, then any +json type."""
    for media in sorted(content):
        if media.split(";")[0].strip().lower() == "application/json":
            return media
    for media in sorted(content):
        if media.split(";")[0].strip().lower().endswith("+json"):
            return media
    return None


def _deref_local(document: Document, value: JsonValue) -> JsonValue:
    """Follow `$ref` chains between parameters, bodies, responses and path items (not schemas)."""
    seen: set[str] = set()
    while isinstance(value, Mapping) and isinstance(value.get("$ref"), str):
        ref = value["$ref"]
        if not ref.startswith("#/") or ref in seen:
            return None
        seen.add(ref)
        node = document.data
        for raw in ref[2:].split("/"):
            part = raw.replace("~1", "/").replace("~0", "~")
            if not isinstance(node, Mapping) or part not in node:
                return None
            node = node[part]
        value = node
    return value
