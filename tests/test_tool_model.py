"""tools.yaml loader: schema_version 2 loads; everything else is refused with file:line."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from agent_greenflag.engine.builtin import comparable
from agent_greenflag.prove.tool_model import (
    FieldType,
    ToolModelError,
    ToolSpec,
    load_tools,
)
from agent_greenflag.rules import CallRef, Field, FieldTest, Op

V1_REASON = (
    "schema_version 1 is no longer read. "
    'Set schema_version: 2 (see README, "properties.yaml and tools.yaml"), '
    "or run 'greenflag init <example>' in a new folder."
)

VALID = """\
schema_version: 2
tools:
  - name: lookup_order
    args:
      order_id: string
    result:
      status: string
      total: number
  - name: issue_refund
    args:
      order_id: string
      amount: number
      express: boolean
    result:
      refunded: number
    ensures:
      - result.refunded <= call.amount
  - name: ping
"""


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "tools.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _tool(tmp_path: Path, name: str) -> ToolSpec:
    tool = load_tools(_write(tmp_path, VALID)).lookup(name)
    if tool is None:
        raise AssertionError(f"{name} not loaded")
    return tool


def _error(path: Path) -> str:
    with pytest.raises(ToolModelError) as caught:
        load_tools(path)
    return str(caught.value)


def test_a_valid_file_lists_the_tool_names_in_order(tmp_path: Path) -> None:
    model = load_tools(_write(tmp_path, VALID))
    assert [tool.name for tool in model.tools] == ["lookup_order", "issue_refund", "ping"]


def test_arg_types_are_read(tmp_path: Path) -> None:
    tool = _tool(tmp_path, "issue_refund")
    assert tool.args["amount"] is FieldType.NUMBER


def test_result_types_are_read(tmp_path: Path) -> None:
    tool = _tool(tmp_path, "lookup_order")
    assert dict(tool.result) == {
        "status": FieldType.STRING,
        "total": FieldType.NUMBER,
    }


def test_an_ensures_fact_is_parsed(tmp_path: Path) -> None:
    tool = _tool(tmp_path, "issue_refund")
    expected = FieldTest(Field("result", "refunded"), Op.LE, CallRef("amount"))
    assert tool.ensures == (expected,)


def test_a_tool_without_ensures_has_none(tmp_path: Path) -> None:
    assert _tool(tmp_path, "ping").ensures == ()


def test_a_tool_without_args_has_none(tmp_path: Path) -> None:
    assert dict(_tool(tmp_path, "ping").args) == {}


def test_a_tool_without_result_has_none(tmp_path: Path) -> None:
    assert dict(_tool(tmp_path, "ping").result) == {}


def test_lookup_of_an_unmodeled_tool_is_none(tmp_path: Path) -> None:
    assert load_tools(_write(tmp_path, VALID)).lookup("rm_rf") is None


def test_schema_version_1_is_refused_with_the_exact_reason(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 1\ntools: []\n")
    assert _error(path) == f"{path}:1: {V1_REASON}"


def test_another_schema_version_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 3\ntools: []\n")
    assert _error(path) == f"{path}:1: unsupported schema_version 3"


def test_a_missing_schema_version_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "tools: []\n")
    assert _error(path) == f"{path}:1: missing schema_version, expected 2"


def test_an_unknown_type_names_the_line_and_field(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\ntools:\n  - name: t\n    args:\n      a: float\n")
    assert _error(path).startswith(f"{path}:5: unknown type 'float' for 'a' in 't'")


def test_an_unknown_key_in_a_tool_is_refused_at_its_line(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\ntools:\n  - name: t\n    colour: red\n")
    assert _error(path) == f"{path}:4: unknown key 'colour' in tool"


def test_an_unknown_top_level_key_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\ntools: []\nextra: 1\n")
    assert _error(path) == f"{path}:3: unknown key 'extra' in top level"


def test_a_duplicate_tool_name_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\ntools:\n  - name: t\n  - name: t\n")
    assert _error(path) == f"{path}:4: duplicate tool 't' (first at line 3)"


def test_a_bad_tool_name_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\ntools:\n  - name: 'a b'\n")
    assert _error(path) == f"{path}:3: bad tool name 'a b'"


def test_a_duplicate_key_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\ntools: []\ntools: []\n")
    assert _error(path) == f"{path}:3: duplicate key 'tools'"


def test_tools_that_is_not_a_list_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\ntools: {}\n")
    assert _error(path) == f"{path}:2: tools must be a list"


def test_args_that_is_not_a_mapping_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\ntools:\n  - name: t\n    args: [a]\n")
    assert _error(path) == f"{path}:4: args of tool 't' must be a mapping"


def test_a_top_level_list_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "- a\n- b\n")
    assert _error(path) == f"{path}:1: the top level must be a mapping"


def test_a_non_string_name_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\ntools:\n  - name: 12\n")
    assert _error(path) == f"{path}:3: tool name must be a string"


def test_ensures_naming_an_unknown_result_field_is_refused(tmp_path: Path) -> None:
    text = "schema_version: 2\ntools:\n  - name: t\n    ensures:\n      - result.x == 1\n"
    path = _write(tmp_path, text)
    assert _error(path) == f"{path}:5: ensures names unknown result field 'x' in 't'"


def test_ensures_naming_an_unknown_arg_is_refused(tmp_path: Path) -> None:
    text = (
        "schema_version: 2\ntools:\n  - name: t\n    result:\n      x: number\n"
        "    ensures:\n      - result.x <= call.nope\n"
    )
    path = _write(tmp_path, text)
    assert _error(path) == f"{path}:7: ensures names unknown arg 'nope' in 't'"


def test_an_ensures_syntax_error_carries_source_and_line(tmp_path: Path) -> None:
    text = (
        "schema_version: 2\ntools:\n  - name: t\n    result:\n      x: number\n"
        "    ensures:\n      - result.x <=\n"
    )
    path = _write(tmp_path, text)
    assert _error(path).startswith(f"{path}:7: ")


def test_an_empty_file_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "")
    assert _error(path) == f"{path}:1: empty file"


def test_invalid_yaml_is_refused_with_its_line(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\ntools: [\n")
    assert _error(path).startswith(f"{path}:3: invalid YAML: ")


def test_a_binary_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "tools.yaml"
    path.write_bytes(b"\xff\xfe\x00\x01\x80binary")
    assert _error(path) == f"{path}:1: file is not valid UTF-8"


def test_control_characters_are_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\x00\ntools: []\n")
    assert _error(path).startswith(f"{path}:1: invalid YAML: ")


def test_a_huge_file_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\ntools: []\n#" + "x" * (1024 * 1024))
    assert _error(path) == f"{path}:1: file is over 1048576 bytes"


def test_deeply_nested_yaml_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\ntools: " + "[" * 50_000 + "]" * 50_000 + "\n")
    assert _error(path) == f"{path}:1: nesting too deep"


def test_an_alias_bomb_is_refused_without_hanging(tmp_path: Path) -> None:
    # The anchors sit in args so the document composes; the first value is a list, not a type.
    fields = ["a0: &a0 [x, x, x, x, x, x, x, x, x]"]
    fields += [f"a{i}: &a{i} [*a{i - 1}, *a{i - 1}, *a{i - 1}, *a{i - 1}]" for i in range(1, 40)]
    body = "".join(f"      {line}\n" for line in fields)
    path = _write(tmp_path, "schema_version: 2\ntools:\n  - name: t\n    args:\n" + body)
    assert _error(path) == f"{path}:5: type of 'a0' must be a string"


def test_an_alias_used_as_a_string_still_loads(tmp_path: Path) -> None:
    text = "schema_version: 2\ntools:\n  - name: t\n    args:\n      a: &s string\n      b: *s\n"
    assert dict(load_tools(_write(tmp_path, text)).tools[0].args) == {
        "a": FieldType.STRING,
        "b": FieldType.STRING,
    }


def test_a_python_object_tag_is_refused_not_constructed(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\ntools: !!python/object/apply:os.system [id]\n")
    assert _error(path) == f"{path}:2: a tool must be a mapping"


def test_a_symlink_is_refused(tmp_path: Path) -> None:
    real = _write(tmp_path, VALID)
    link = tmp_path / "link.yaml"
    link.symlink_to(real)
    assert _error(link) == f"{link}:1: refusing symlink"


def test_a_directory_is_refused(tmp_path: Path) -> None:
    assert _error(tmp_path) == f"{tmp_path}:1: not a regular file"


def test_a_fifo_is_refused_without_blocking(tmp_path: Path) -> None:
    fifo = tmp_path / "tools.yaml"
    os.mkfifo(fifo)
    messages: list[str] = []
    worker = threading.Thread(target=lambda: messages.append(_error(fifo)), daemon=True)
    worker.start()
    worker.join(timeout=10)
    if worker.is_alive():  # release a blocked opener so the thread can end
        fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
        os.close(fd)
        worker.join(timeout=5)
    assert messages == [f"{fifo}:1: not a regular file"]


def test_a_symlink_to_a_missing_file_is_refused(tmp_path: Path) -> None:
    link = tmp_path / "dangling.yaml"
    link.symlink_to(tmp_path / "gone.yaml")
    assert _error(link) == f"{link}:1: refusing symlink"


def test_schema_version_1_with_extra_keys_gets_the_v1_message(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 1\nrules: []\n")
    assert _error(path) == f"{path}:1: {V1_REASON}"


def _fact_file(tmp_path: Path, result_type: str, fact: str, arg_type: str = "string") -> Path:
    text = (
        f"schema_version: 2\ntools:\n  - name: t\n    args:\n      a: {arg_type}\n"
        f"    result:\n      r: {result_type}\n    ensures:\n      - {fact}\n"
    )
    return _write(tmp_path, text)


@pytest.mark.parametrize(
    ("result_type", "fact"),
    [
        ("string", "result.r == 1"),
        ("number", 'result.r == "x"'),
        ("integer", "result.r == true"),
        ("boolean", "result.r == 1"),
        ("boolean", "result.r > 1"),
        ("string", 'result.r < "b"'),
        ("string", "result.r >= 1"),
        ("number", 'result.r matches "a*"'),
        ("boolean", 'result.r not matches "a*"'),
    ],
)
def test_an_ensures_fact_the_engine_could_not_decide_is_refused(
    tmp_path: Path, result_type: str, fact: str
) -> None:
    assert _error(_fact_file(tmp_path, result_type, fact)).startswith(f"{tmp_path}/tools.yaml:9: ")


def test_a_call_arg_of_the_wrong_type_is_refused(tmp_path: Path) -> None:
    path = _fact_file(tmp_path, "number", "result.r <= call.a", arg_type="string")
    assert _error(path) == (
        f"{path}:9: ensures compares result.r (number) <= a string value in 't'; "
        "the engine would never hold it"
    )


def test_an_integer_arg_may_bound_a_number_result(tmp_path: Path) -> None:
    path = _fact_file(tmp_path, "number", "result.r <= call.a", arg_type="integer")
    assert len(load_tools(path).tools[0].ensures) == 1


def test_a_string_pattern_on_a_string_result_loads(tmp_path: Path) -> None:
    path = _fact_file(tmp_path, "string", 'result.r matches "a*"')
    assert len(load_tools(path).tools[0].ensures) == 1


@pytest.mark.parametrize(
    ("left", "op", "right", "expected"),
    [
        ("integer", Op.LE, "number", True),
        ("number", Op.EQ, "integer", True),
        ("string", Op.EQ, "string", True),
        ("string", Op.LT, "string", False),
        ("string", Op.EQ, "integer", False),
        ("boolean", Op.NE, "boolean", True),
        ("boolean", Op.GT, "boolean", False),
        ("string", Op.MATCHES, "string", True),
        ("integer", Op.MATCHES, "string", False),
    ],
)
def test_comparable_says_whether_the_engine_can_decide(
    left: str, op: Op, right: str, expected: bool
) -> None:
    assert comparable(left, op, right) is expected


def test_a_string_schema_version_must_be_the_integer_2(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: '2'\ntools: []\n")
    assert _error(path) == f"{path}:1: schema_version must be the integer 2"


def test_a_type_message_uses_an_before_integer(tmp_path: Path) -> None:
    path = _fact_file(tmp_path, "string", "result.r == 5")
    assert " == an integer value in 't'" in _error(path)


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "nope.yaml"
    assert _error(path) == f"{path}:1: file not found"
