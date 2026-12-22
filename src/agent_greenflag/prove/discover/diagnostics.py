"""What discover could not carry into tools.yaml, and what that means for a proof.

Every diagnostic names its tool, the source location (a file and a JSON pointer) and the
consequence. Severity decides the exit code: a lossy one is refused unless --allow-lossy, a fatal
one always is. Codes are stable: tests and docs/DISCOVER.md name them.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Severity(StrEnum):
    LOSSY = "lossy"
    FATAL = "fatal"


@dataclass(frozen=True, slots=True)
class Kind:
    """One diagnostic code: its severity and what it does to the generated model."""

    code: str
    severity: Severity
    consequence: str


OMITTED = "omitted from tools.yaml, so no rule or property can name it"

OPTIONAL = Kind(
    "optional",
    Severity.LOSSY,
    "declared as always present: a proof assumes every call carries it",
)
NULLABLE = Kind(
    "nullable", Severity.LOSSY, "declared without null: a proof assumes it is never null"
)
ENUM = Kind(
    "enum", Severity.LOSSY, "declared as its base type: a proof considers values outside the list"
)
CONSTRAINT = Kind(
    "constraint",
    Severity.LOSSY,
    "declared as its base type: a proof considers values the source would reject",
)
ARRAY = Kind("array", Severity.LOSSY, OMITTED)
UNION = Kind("union", Severity.LOSSY, OMITTED)
UNTYPED = Kind("untyped", Severity.LOSSY, OMITTED)
OPEN_OBJECT = Kind("open-object", Severity.LOSSY, OMITTED)
REMOTE_REF = Kind("remote-ref", Severity.LOSSY, OMITTED + "; remote references are never fetched")
REF_CYCLE = Kind("ref-cycle", Severity.LOSSY, OMITTED + "; the reference repeats itself")
FIELD_NAME = Kind("field-name", Severity.LOSSY, OMITTED + "; tools.yaml cannot spell the name")
TOO_DEEP = Kind("too-deep", Severity.LOSSY, OMITTED + "; tools.yaml nests at most 8 levels")
TOOL_NAME = Kind(
    "tool-name", Severity.LOSSY, "tool omitted: tools.yaml cannot spell the name, so rules cannot"
)
MISSING_OPERATION_ID = Kind(
    "missing-operation-id",
    Severity.LOSSY,
    "operation omitted: without an operationId it has no stable tool name",
)
UNSUPPORTED_PARAMETER = Kind("unsupported-parameter", Severity.LOSSY, OMITTED)
UNSUPPORTED_CONTENT = Kind("unsupported-content", Severity.LOSSY, OMITTED)
AMBIGUOUS_SUCCESS = Kind(
    "ambiguous-success",
    Severity.LOSSY,
    "result omitted: more than one success response has a JSON schema",
)
RESULT_NOT_OBJECT = Kind(
    "result-not-object", Severity.LOSSY, "result omitted: only an object's fields can be modeled"
)
DOTTED_NAME = Kind(
    "dotted-name",
    Severity.FATAL,
    "refused: tools.yaml reads a dot as nesting, so the field would mean something else",
)
NAME_COLLISION = Kind(
    "name-collision", Severity.FATAL, "refused: two source fields would share one name"
)
DUPLICATE_TOOL = Kind("duplicate-tool", Severity.FATAL, "refused: tool names must be unique")
INVALID = Kind("invalid", Severity.FATAL, "refused: the source does not have the expected shape")


@dataclass(frozen=True, slots=True)
class Diagnostic:
    """One finding. `location` is `<file>#<JSON pointer>` or another source position."""

    kind: Kind
    tool: str
    location: str
    message: str

    @property
    def severity(self) -> Severity:
        return self.kind.severity

    def line(self) -> str:
        tool = f"{self.tool}: " if self.tool else ""
        return (
            f"{self.kind.severity} {self.kind.code}: {tool}{self.message} "
            f"({self.location}). {self.kind.consequence[0].upper()}{self.kind.consequence[1:]}."
        )


def sort_key(diagnostic: Diagnostic) -> tuple[str, str, str, str]:
    return (diagnostic.tool, diagnostic.location, diagnostic.kind.code, diagnostic.message)


class DiscoverError(Exception):
    """The source cannot be read or reached at all: exit 2 with this one-line message."""
