"""Map JSON Schema (as MCP, plain JSON Schema files and OpenAPI use it) onto tools.yaml fields.

tools.yaml types a field as string, integer, number or boolean, and names a nested value with a
dotted path. This module keeps what fits exactly and reports everything else (diagnostics.py):

- string, integer, number and boolean leaves, and objects with declared properties, are kept;
  nested leaves become dotted names (`details.kind`).
- optional, nullable, enum and range or format constraints keep the field with its base type and
  report the loss: the model says less than the source.
- arrays, unions, untyped values, open objects, remote or cyclic references and names tools.yaml
  cannot spell are omitted and reported. A field is never coerced to string.
- a property whose own name has a dot is refused: tools.yaml would read it as nesting.

Only local references (`#/...`) are followed, inside the document the schema came from.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from agent_greenflag.prove.discover import diagnostics as kinds
from agent_greenflag.prove.discover.diagnostics import Diagnostic, Kind
from agent_greenflag.prove.discover.source_io import JsonValue, pointer
from agent_greenflag.prove.tool_model import FieldType

MAX_DEPTH = 8
_FIELD_PART = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_SCALARS = {
    "string": FieldType.STRING,
    "integer": FieldType.INTEGER,
    "number": FieldType.NUMBER,
    "boolean": FieldType.BOOLEAN,
}
_KNOWN_TYPES = frozenset({*_SCALARS, "object", "array", "null"})
# Keywords that describe a value without constraining it: dropping them loses nothing a proof uses.
ANNOTATIONS = frozenset(
    {
        "$schema",
        "$id",
        "$anchor",
        "$comment",
        "$defs",
        "definitions",
        "title",
        "description",
        "examples",
        "example",
        "default",
        "deprecated",
        "readOnly",
        "writeOnly",
        "externalDocs",
        "xml",
    }
)
_HANDLED = frozenset({"type", "nullable", "enum", "const", "allOf"})
_OBJECT_HANDLED = frozenset({"properties", "required"})


@dataclass(frozen=True, slots=True)
class Document:
    """A JSON document that local references resolve against.

    `base` is the pointer of the schema root inside `file`, so a diagnostic can name the real
    position: an MCP tool's `#/$defs/x` lives at `<file>#/tools/0/inputSchema/$defs/x`.
    """

    file: str
    base: str
    data: JsonValue
    shown_as: tuple[str, str] = ("", "")

    def location(self, at: str) -> str:
        """Where `at` is in the file. `shown_as` (prefix, replacement) renames a wrapper's path."""
        prefix, replacement = self.shown_as
        if prefix and at.startswith(prefix):
            at = replacement + at[len(prefix) :]
        return f"{self.file}#{self.base}{at}"


@dataclass(frozen=True, slots=True)
class _Ref:
    """A local reference already being expanded on this path, for cycle detection."""

    target: str


class Mapper:
    """Maps the schemas of one tool. Fields go into the caller's dict; findings into `found`."""

    def __init__(self, tool: str, found: list[Diagnostic]) -> None:
        self._tool = tool
        self._found = found

    def object_fields(
        self, document: Document, schema: JsonValue, at: str, *, required: bool = True
    ) -> dict[str, FieldType] | None:
        """The fields of an object schema, or None when the schema is not an object.

        `required` False marks every top-level field optional, as an OpenAPI request body that
        is not required does.
        """
        resolved = self._deref(document, schema, at, (), "the schema")
        if resolved is None:
            return None
        schema, at, refs = resolved
        if schema is True:
            return {}
        if not isinstance(schema, Mapping) or _types(schema) not in (["object"], None):
            return None
        fields: dict[str, FieldType] = {}
        self._extra_keywords(document, schema, at, "the top level", _OBJECT_HANDLED)
        self._properties(document, schema, at, (), refs, fields, all_required=required)
        return fields

    def _properties(
        self,
        document: Document,
        schema: Mapping[str, JsonValue],
        at: str,
        parts: tuple[str, ...],
        refs: tuple[_Ref, ...],
        fields: dict[str, FieldType],
        *,
        all_required: bool,
    ) -> None:
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        label = ".".join(parts) or "the top level"
        if not isinstance(properties, Mapping):
            self._note(
                kinds.INVALID, document, at + "/properties", f"{label}: properties is not an object"
            )
            return
        if not isinstance(required, list) or not all(isinstance(r, str) for r in required):
            self._note(
                kinds.INVALID,
                document,
                at + "/required",
                f"{label}: required is not a list of names",
            )
            return
        for index, name in enumerate(required):
            if name not in properties:
                missing = ".".join((*parts, name))
                self._note(
                    kinds.UNTYPED,
                    document,
                    at + pointer("required", index),
                    f"required field {missing!r} has no property definition",
                )
        for name in sorted(properties):
            child_at = at + pointer("properties", name)
            child_parts = (*parts, name)
            dotted = ".".join(child_parts)
            if "." in name:
                self._note(kinds.DOTTED_NAME, document, child_at, f"field {name!r} has a dot")
                continue
            if not _FIELD_PART.fullmatch(name):
                self._note(kinds.FIELD_NAME, document, child_at, f"field {dotted!r}")
                continue
            if len(child_parts) > MAX_DEPTH:
                self._note(kinds.TOO_DEEP, document, child_at, f"field {dotted!r}")
                continue
            is_required = all_required and name in required
            self._field(
                document, properties[name], child_at, child_parts, is_required, refs, fields
            )

    def _field(
        self,
        document: Document,
        schema: JsonValue,
        at: str,
        parts: tuple[str, ...],
        required: bool,
        refs: tuple[_Ref, ...],
        fields: dict[str, FieldType],
    ) -> None:
        name = ".".join(parts)
        resolved = self._deref(document, schema, at, refs, f"field {name!r}")
        if resolved is None:
            return
        schema, at, refs = resolved
        if schema is True or schema == {}:
            self._note(kinds.UNTYPED, document, at, f"field {name!r} has no type")
            return
        if schema is False:
            self._note(kinds.UNTYPED, document, at, f"field {name!r} allows no value")
            return
        if not isinstance(schema, Mapping):
            self._note(kinds.INVALID, document, at, f"field {name!r}: schema is not an object")
            return
        schema = self._single_all_of(document, schema, at, name)
        if schema is None:
            return
        for keyword in ("oneOf", "anyOf", "allOf", "not", "if"):
            if keyword in schema:
                self._note(kinds.UNION, document, at, f"field {name!r} uses {keyword}")
                return
        types = _types(schema)
        if types is None:
            types = _enum_types(schema)
        if types is None:
            self._note(kinds.UNTYPED, document, at, f"field {name!r} has no type")
            return
        unknown = [t for t in types if t not in _KNOWN_TYPES]
        if unknown:
            self._note(
                kinds.INVALID, document, at, f"field {name!r} has unknown type {unknown[0]!r}"
            )
            return
        if "null" in types or schema.get("nullable") is True:
            self._note(kinds.NULLABLE, document, at, f"field {name!r} may be null")
            types = [t for t in types if t != "null"]
        if set(types) == {"integer", "number"}:
            types = ["number"]
        if not types:
            self._note(kinds.UNTYPED, document, at, f"field {name!r} can only be null")
            return
        if len(types) > 1:
            self._note(kinds.UNION, document, at, f"field {name!r} is one of {', '.join(types)}")
            return
        kind = types[0]
        if kind == "array":
            self._note(kinds.ARRAY, document, at, f"field {name!r} is an array")
            return
        if not required:
            self._note(kinds.OPTIONAL, document, at, f"field {name!r} is optional")
        if "enum" in schema or "const" in schema:
            self._note(kinds.ENUM, document, at, f"field {name!r} allows only listed values")
        if kind == "object":
            if not isinstance(schema.get("properties"), Mapping) or not schema["properties"]:
                self._note(
                    kinds.OPEN_OBJECT, document, at, f"field {name!r} has no declared properties"
                )
            self._extra_keywords(document, schema, at, f"field {name!r}", _OBJECT_HANDLED)
            self._properties(document, schema, at, parts, refs, fields, all_required=True)
            return
        self._extra_keywords(document, schema, at, f"field {name!r}", frozenset())
        fields[name] = _SCALARS[kind]

    def _single_all_of(
        self, document: Document, schema: Mapping[str, JsonValue], at: str, name: str
    ) -> Mapping[str, JsonValue] | None:
        """`allOf: [X]` beside annotations only is X: OpenAPI uses it to describe a $ref."""
        all_of = schema.get("allOf")
        if not isinstance(all_of, list) or len(all_of) != 1:
            return schema
        if set(schema) - ANNOTATIONS - {"allOf"}:
            return schema
        resolved = self._deref(document, all_of[0], at + "/allOf/0", (), f"field {name!r}")
        if resolved is None:
            return None
        inner = resolved[0]
        return inner if isinstance(inner, Mapping) else schema

    def _deref(
        self,
        document: Document,
        schema: JsonValue,
        at: str,
        refs: tuple[_Ref, ...],
        what: str,
    ) -> tuple[JsonValue, str, tuple[_Ref, ...]] | None:
        while isinstance(schema, Mapping) and "$ref" in schema:
            ref = schema["$ref"]
            if not isinstance(ref, str):
                self._note(kinds.INVALID, document, at, f"{what}: $ref is not a string")
                return None
            if ref != "#" and not ref.startswith("#/"):
                self._note(kinds.REMOTE_REF, document, at, f"{what} refers to {ref!r}")
                return None
            if any(seen.target == ref for seen in refs):
                self._note(kinds.REF_CYCLE, document, at, f"{what} refers back to {ref!r}")
                return None
            siblings = sorted(set(schema) - ANNOTATIONS - {"$ref"})
            if siblings:
                listed = ", ".join(siblings)
                self._note(
                    kinds.CONSTRAINT,
                    document,
                    at,
                    f"{what}: keywords beside $ref ({listed}) are not modeled",
                )
            target = _resolve(document.data, ref[1:])
            if target is _MISSING:
                self._note(
                    kinds.INVALID, document, at, f"{what}: reference {ref!r} does not resolve"
                )
                return None
            refs = (*refs, _Ref(ref))
            at = ref[1:]
            schema = target
        return schema, at, refs

    def _extra_keywords(
        self,
        document: Document,
        schema: Mapping[str, JsonValue],
        at: str,
        what: str,
        handled: frozenset[str],
    ) -> None:
        extra = sorted(
            key
            for key in schema
            if key not in ANNOTATIONS
            and key not in _HANDLED
            and key not in handled
            and not key.startswith("x-")
        )
        if extra:
            self._note(kinds.CONSTRAINT, document, at, f"{what}: {', '.join(extra)} not modeled")

    def _note(self, kind: Kind, document: Document, at: str, message: str) -> None:
        self._found.append(Diagnostic(kind, self._tool, document.location(at), message))


def _types(schema: Mapping[str, JsonValue]) -> list[str] | None:
    """The declared types; a schema with properties and no type is an object. None: untyped."""
    declared = schema.get("type")
    if isinstance(declared, str):
        return [declared]
    if isinstance(declared, list) and all(isinstance(t, str) for t in declared):
        return list(dict.fromkeys(declared))
    if declared is None and "properties" in schema:
        return ["object"]
    return None if declared is None else [str(declared)]


def _enum_types(schema: Mapping[str, JsonValue]) -> list[str] | None:
    """The types of an enum's or const's values, for a schema that lists values but no type."""
    listed = schema.get("enum")
    values: Sequence[JsonValue]
    if "const" in schema:
        values = [schema["const"]]
    elif isinstance(listed, list):
        values = listed
    else:
        return None
    found: list[str] = []
    for value in values:
        if value is None:
            name = "null"
        elif isinstance(value, bool):
            name = "boolean"
        elif isinstance(value, int):
            name = "integer"
        elif isinstance(value, float):
            name = "number"
        elif isinstance(value, str):
            name = "string"
        elif isinstance(value, list):
            name = "array"
        else:
            name = "object"
        if name not in found:
            found.append(name)
    return found or None


_MISSING = object()


def _resolve(data: JsonValue, path: str) -> JsonValue:
    """Follow an RFC 6901 pointer ("" is the root). Returns _MISSING when it does not resolve."""
    node = data
    if not path:
        return node
    for raw in path.split("/")[1:]:
        part = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, Mapping) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            return _MISSING
    return node
