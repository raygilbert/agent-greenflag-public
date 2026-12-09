"""properties.yaml loader and the reference check against tools.yaml."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from agent_greenflag.prove.properties import PropertiesError, Property, load_properties
from agent_greenflag.prove.tool_model import (
    ReferenceCheckError,
    ToolModel,
    check_references,
    load_tools,
)
from agent_greenflag.rules import CallTest, Op, parse_rules

V1_REASON = (
    "schema_version 1 is no longer read. "
    'Set schema_version: 2 (see README, "properties.yaml and tools.yaml"), '
    "or run 'greenflag init <example>' in a new folder."
)

VALID = """\
schema_version: 2
properties:
  - id: refund-only-after-terms
    text: Never refund before the customer accepted the terms.
    never: issue_refund when unseen terms_response where result.accepted == true
  - id: no-big-refunds
    text: Never refund more than 500.
    never: issue_refund when call.amount > 500
"""

TOOLS = """\
schema_version: 2
tools:
  - name: lookup_order
    args:
      order_id: string
    result:
      status: string
      total: number
  - name: terms_response
    args:
      order_id: string
    result:
      accepted: boolean
  - name: issue_refund
    args:
      order_id: string
      amount: number
      note: string
"""

RULES = "forbid cap on issue_refund when call.amount > 500\n"


def _write(tmp_path: Path, text: str, name: str = "properties.yaml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _error(path: Path) -> str:
    with pytest.raises(PropertiesError) as caught:
        load_properties(path)
    return str(caught.value)


def _entry(never: str) -> str:
    return f"schema_version: 2\nproperties:\n  - id: p\n    text: t\n    never: {never}\n"


def _model(tmp_path: Path) -> ToolModel:
    return load_tools(_write(tmp_path, TOOLS, "tools.yaml"))


def _check_error(tmp_path: Path, never: str = "ping", rules: str = RULES) -> str:
    props_path = _write(tmp_path, _entry(never))
    rules_path = _write(tmp_path, rules, "rules.dw")
    with pytest.raises(ReferenceCheckError) as caught:
        check_references(
            _model(tmp_path),
            parse_rules(rules, str(rules_path)),
            load_properties(props_path),
            rules_path,
            props_path,
        )
    return str(caught.value)


def _loaded(tmp_path: Path, text: str = VALID) -> tuple[Property, ...]:
    return load_properties(_write(tmp_path, text))


def test_a_valid_file_lists_the_ids_in_order(tmp_path: Path) -> None:
    assert [p.id for p in _loaded(tmp_path)] == ["refund-only-after-terms", "no-big-refunds"]


def test_a_property_keeps_its_text(tmp_path: Path) -> None:
    assert _loaded(tmp_path)[1].text == "Never refund more than 500."


def test_a_property_keeps_its_tool(tmp_path: Path) -> None:
    assert _loaded(tmp_path)[1].tool == "issue_refund"


def test_a_property_keeps_its_parsed_conditions(tmp_path: Path) -> None:
    assert _loaded(tmp_path)[1].conditions == (CallTest("amount", Op.GT, 500),)


def test_a_property_keeps_its_entry_line(tmp_path: Path) -> None:
    assert _loaded(tmp_path)[1].line == 6


def test_an_empty_properties_list_loads(tmp_path: Path) -> None:
    assert _loaded(tmp_path, "schema_version: 2\nproperties: []\n") == ()


def test_schema_version_1_is_refused_with_the_exact_reason(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 1\nproperties: []\n")
    assert _error(path) == f"{path}:1: {V1_REASON}"


def test_schema_version_is_checked_before_unknown_keys(tmp_path: Path) -> None:
    path = _write(tmp_path, "extra: 1\nschema_version: 1\n")
    assert _error(path) == f"{path}:2: {V1_REASON}"


def test_a_missing_schema_version_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "properties: []\n")
    assert _error(path) == f"{path}:1: missing schema_version, expected 2"


def test_a_duplicate_id_is_refused_at_the_second_entry(tmp_path: Path) -> None:
    text = VALID + "  - id: no-big-refunds\n    text: again\n    never: ping\n"
    path = _write(tmp_path, text)
    assert _error(path) == f"{path}:9: duplicate property id 'no-big-refunds' (first at line 6)"


def test_a_bad_id_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, _entry("x").replace("id: p", "id: has space"))
    assert _error(path) == f"{path}:3: bad property id 'has space'"


def test_a_missing_never_is_refused_at_the_entry(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\nproperties:\n  - id: p\n    text: t\n")
    assert _error(path) == f"{path}:3: property is missing 'never'"


def test_a_missing_id_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\nproperties:\n  - text: t\n    never: x\n")
    assert _error(path) == f"{path}:3: property is missing 'id'"


def test_an_empty_text_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, _entry("x").replace("text: t", "text: ' '"))
    assert _error(path) == f"{path}:4: property text must not be empty"


def test_a_non_string_text_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, _entry("x").replace("text: t", "text: 5"))
    assert _error(path) == f"{path}:4: property text must be a string"


def test_a_never_syntax_error_names_the_never_line(tmp_path: Path) -> None:
    text = VALID + "  - id: third\n    text: t\n    never: ping when bogus words\n"
    path = _write(tmp_path, text)
    assert _error(path).startswith(f"{path}:11: unknown condition ")


def test_an_unknown_key_in_an_entry_is_refused_at_its_line(tmp_path: Path) -> None:
    path = _write(tmp_path, _entry("ping") + "    colour: red\n")
    assert _error(path) == f"{path}:6: unknown key 'colour' in property"


def test_an_unknown_top_level_key_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\nproperties: []\nextra: 1\n")
    assert _error(path) == f"{path}:3: unknown key 'extra' in top level"


def test_properties_that_is_not_a_list_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\nproperties: {}\n")
    assert _error(path) == f"{path}:2: properties must be a list"


def test_a_missing_properties_key_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\n")
    assert _error(path) == f"{path}:1: missing 'properties'"


def test_an_empty_file_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "")
    assert _error(path) == f"{path}:1: empty file"


def test_invalid_yaml_is_refused_with_its_line(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\nproperties: [\n")
    assert _error(path).startswith(f"{path}:3: invalid YAML: ")


def test_a_binary_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "properties.yaml"
    path.write_bytes(b"\xff\xfe\x00\x01\x80binary")
    assert _error(path) == f"{path}:1: file is not valid UTF-8"


def test_a_huge_file_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "schema_version: 2\nproperties: []\n#" + "x" * (1024 * 1024))
    assert _error(path) == f"{path}:1: file is over 1048576 bytes"


def test_an_alias_bomb_is_refused_without_hanging(tmp_path: Path) -> None:
    rows = ["a0: &a0 [x, x, x, x, x, x, x, x, x]"]
    rows += [f"a{i}: &a{i} [*a{i - 1}, *a{i - 1}, *a{i - 1}, *a{i - 1}]" for i in range(1, 40)]
    body = "".join(f"    {row}\n" for row in rows)
    path = _write(tmp_path, _entry("ping") + body)
    done: list[str] = []
    worker = threading.Thread(target=lambda: done.append(_error(path)), daemon=True)
    worker.start()
    worker.join(timeout=10)
    assert done == [f"{path}:6: unknown key 'a0' in property"]


def test_a_symlink_is_refused(tmp_path: Path) -> None:
    real = _write(tmp_path, VALID, "real.yaml")
    link = tmp_path / "properties.yaml"
    link.symlink_to(real)
    assert _error(link) == f"{link}:1: refusing symlink"


def test_a_fifo_is_refused_without_blocking(tmp_path: Path) -> None:
    fifo = tmp_path / "properties.yaml"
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


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "nope.yaml"
    assert _error(path) == f"{path}:1: file not found"


def test_references_that_all_exist_pass(tmp_path: Path) -> None:
    props = _write(tmp_path, VALID)
    rules = _write(tmp_path, RULES, "rules.dw")
    verified = check_references(
        _model(tmp_path), parse_rules(RULES, str(rules)), load_properties(props), rules, props
    )
    assert verified == ("issue_refund", "terms_response")


def test_an_unknown_property_tool_names_file_line_and_name(tmp_path: Path) -> None:
    message = _check_error(tmp_path, "teleport")
    assert message == (
        f"{tmp_path / 'properties.yaml'}:3: property 'p': names unknown tool 'teleport'"
    )


def test_an_unknown_rule_tool_names_the_rules_file_and_line(tmp_path: Path) -> None:
    message = _check_error(tmp_path, "lookup_order", "\nforbid r1 on teleport\n")
    assert message == f"{tmp_path / 'rules.dw'}:2: rule 'r1': names unknown tool 'teleport'"


def test_an_unknown_call_arg_is_refused(tmp_path: Path) -> None:
    message = _check_error(tmp_path, 'issue_refund when call.colour == "red"')
    assert message.endswith("names unknown arg 'colour' of tool 'issue_refund'")


def test_an_unknown_call_ref_value_is_refused(tmp_path: Path) -> None:
    never = "issue_refund when seen lookup_order where arg.order_id == call.nope"
    assert _check_error(tmp_path, never).endswith("names unknown arg 'nope' of tool 'issue_refund'")


def test_an_unknown_earlier_arg_is_refused(tmp_path: Path) -> None:
    never = 'issue_refund when seen lookup_order where arg.sku == "a"'
    assert _check_error(tmp_path, never).endswith("names unknown arg 'sku' of tool 'lookup_order'")


def test_an_unknown_result_field_is_refused(tmp_path: Path) -> None:
    never = 'issue_refund when seen lookup_order where result.colour == "a"'
    message = _check_error(tmp_path, never)
    assert message.endswith("names unknown result field 'colour' of tool 'lookup_order'")


def test_an_unknown_rule_result_field_is_refused(tmp_path: Path) -> None:
    rules = 'forbid r1 on issue_refund when seen lookup_order where result.colour == "a"\n'
    message = _check_error(tmp_path, "lookup_order", rules)
    assert message == (
        f"{tmp_path / 'rules.dw'}:1: rule 'r1': "
        "names unknown result field 'colour' of tool 'lookup_order'"
    )


def test_an_unknown_seen_tool_is_refused(tmp_path: Path) -> None:
    message = _check_error(tmp_path, "issue_refund when seen teleport")
    assert message.endswith("names unknown tool 'teleport'")


def test_a_type_mismatch_against_a_literal_is_refused(tmp_path: Path) -> None:
    message = _check_error(tmp_path, 'issue_refund when call.amount == "lots"')
    assert message.endswith(
        "compares call.amount (number) == a string value; the engine could never decide it"
    )


def test_a_type_mismatch_between_fields_is_refused(tmp_path: Path) -> None:
    never = "issue_refund when seen lookup_order where result.total == call.note"
    assert "compares result.total (number) == a string value" in _check_error(tmp_path, never)


def test_a_boolean_result_ordered_against_a_number_is_refused(tmp_path: Path) -> None:
    never = "issue_refund when seen terms_response where result.accepted > 1"
    assert "compares result.accepted (boolean) > an integer value" in _check_error(tmp_path, never)


def test_summing_a_string_arg_is_refused(tmp_path: Path) -> None:
    never = "issue_refund when sum issue_refund.note > 5"
    assert _check_error(tmp_path, never).endswith(
        "sums issue_refund.note (string), which is not a number"
    )


def test_a_type_mismatch_in_a_rule_is_refused(tmp_path: Path) -> None:
    rules = 'forbid r1 on issue_refund when call.amount == "x"\n'
    assert _check_error(tmp_path, "lookup_order", rules).startswith(
        f"{tmp_path / 'rules.dw'}:1: rule 'r1': "
    )


def test_property_ids_differing_only_in_case_are_duplicates(tmp_path: Path) -> None:
    text = (
        "schema_version: 2\nproperties:\n"
        "  - id: Foo\n    text: t\n    never: ping\n"
        "  - id: foo\n    text: t\n    never: ping\n"
    )
    assert _error(_write(tmp_path, text)).endswith(
        ":6: duplicate property id 'foo' (first at line 3)"
    )


@pytest.mark.parametrize(
    ("never", "reason"),
    [
        ("lookup_order when count teleport >= 1", "names unknown tool 'teleport'"),
        (
            'lookup_order when count lookup_order where result.zzz == "a" >= 1',
            "names unknown result field 'zzz' of tool 'lookup_order'",
        ),
        (
            "issue_refund when sum issue_refund.zzz > 5",
            "names unknown arg 'zzz' of tool 'issue_refund'",
        ),
        ("issue_refund when sum teleport.amount > 5", "names unknown tool 'teleport'"),
        (
            "issue_refund when sum issue_refund.amount + call.zzz > 5",
            "names unknown arg 'zzz' of tool 'issue_refund'",
        ),
        (
            "issue_refund when sum issue_refund.amount + call.note > 5",
            "sums call.note (string), which is not a number",
        ),
        (
            'issue_refund when unseen lookup_order where arg.zzz == "a"',
            "names unknown arg 'zzz' of tool 'lookup_order'",
        ),
        (
            "issue_refund when call.note matches call.order_id",
            "uses call.order_id as the pattern of call.note matches; "
            "a pattern must be a string literal",
        ),
    ],
)
def test_property_reference_failures_name_the_reason(
    tmp_path: Path, never: str, reason: str
) -> None:
    assert _check_error(tmp_path, never).endswith(reason)


@pytest.mark.parametrize(
    ("rule", "reason"),
    [
        (
            "forbid r1 on issue_refund when call.zzz > 5\n",
            "names unknown arg 'zzz' of tool 'issue_refund'",
        ),
        (
            'forbid r1 on issue_refund when seen lookup_order where result.zzz == "a"\n',
            "names unknown result field 'zzz' of tool 'lookup_order'",
        ),
        (
            "forbid r1 on issue_refund when call.note not matches call.zzz\n",
            "names unknown arg 'zzz' of tool 'issue_refund'",
        ),
    ],
)
def test_rule_reference_failures_name_the_reason(tmp_path: Path, rule: str, reason: str) -> None:
    assert _check_error(tmp_path, "lookup_order", rule).endswith(reason)
