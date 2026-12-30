"""Issue 30: `greenflag discover` turns local tool definitions into a reviewable tools.yaml.

Each source is a fixture under examples/discover (the ones docs/DISCOVER.md runs) or a small
synthetic schema written by the test. Every case checks the exit code, the stderr diagnostics
and, when something is written, that the production loader reads it.
"""

from __future__ import annotations

import json
import random
from collections.abc import Mapping
from pathlib import Path

import pytest

from agent_greenflag.cli import main
from agent_greenflag.prove.tool_model import FieldType, load_tools

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "discover"
REFUND_ARGS = {"order": FieldType.STRING, "amount": FieldType.INTEGER}
TERMS_ARGS = {"order": FieldType.STRING}
TERMS_RESULT = {"order": FieldType.STRING, "accepted": FieldType.BOOLEAN}


def _discover(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(["discover", *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _model(text: str, tmp_path: Path) -> dict[str, tuple[dict[str, str], dict[str, str]]]:
    path = tmp_path / "read-back.yaml"
    path.write_text(text)
    return {t.name: (dict(t.args), dict(t.result)) for t in load_tools(path).tools}


def _mcp(tmp_path: Path, *tools: Mapping[str, object], name: str = "tools.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps({"tools": list(tools)}))
    return path


def _tool(
    name: str, properties: dict[str, object], required: list[str] | None = None
) -> dict[str, object]:
    schema: dict[str, object] = {"type": "object", "properties": properties}
    schema["required"] = list(properties) if required is None else required
    return {"name": name, "inputSchema": schema}


def _openapi(tmp_path: Path, document: dict[str, object]) -> Path:
    path = tmp_path / "openapi.json"
    path.write_text(
        json.dumps({"openapi": "3.1.0", "info": {"title": "t", "version": "1"}, **document})
    )
    return path


class TestEquivalentSources:
    """Scenario: the refund fixtures from three sources give the same model."""

    def test_json_schema_folder_gives_the_arguments(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        code, out, err = _discover(capsys, "--json-schema", str(EXAMPLES / "schemas"))
        assert (code, err) == (0, "")
        assert _model(out, tmp_path) == {
            "refund": (REFUND_ARGS, {}),
            "terms_response": (TERMS_ARGS, {}),
        }

    @pytest.mark.parametrize(
        "source", [("--mcp-tools", "mcp-tools.json"), ("--openapi", "openapi.yaml")]
    )
    def test_mcp_and_openapi_give_arguments_and_results(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path, source: tuple[str, str]
    ) -> None:
        code, out, err = _discover(capsys, source[0], str(EXAMPLES / source[1]))
        assert (code, err) == (0, "")
        assert _model(out, tmp_path) == {
            "refund": (REFUND_ARGS, {}),
            "terms_response": (TERMS_ARGS, TERMS_RESULT),
        }

    def test_no_ensures_are_invented(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        _, out, _ = _discover(capsys, "--openapi", str(EXAMPLES / "openapi.yaml"))
        path = tmp_path / "tools.yaml"
        path.write_text(out)
        assert all(tool.ensures == () for tool in load_tools(path).tools)
        assert "ensures:" not in out


class TestRefundWorkspace:
    """Scenario: a generated model replaces the starter one and check still proves."""

    def test_check_accepts_the_generated_model(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        assert main(["init", "refunds"]) == 0
        code, _, _ = _discover(
            capsys,
            "--mcp-tools",
            str(EXAMPLES / "mcp-tools.json"),
            "--out",
            "tools.yaml",
            "--force",
        )
        assert code == 0
        assert main(["check", "--depth", "4"]) == 0


class TestMapping:
    """Scenario: what fits is kept exactly; every loss is named with tool, location, consequence."""

    def test_nested_object_leaves_become_dotted_fields(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        details = {
            "type": "object",
            "properties": {"kind": {"type": "string"}},
            "required": ["kind"],
        }
        path = _mcp(tmp_path, _tool("ship", {"details": details, "weight": {"type": "number"}}))
        code, out, err = _discover(capsys, "--mcp-tools", str(path))
        assert (code, err) == (0, "")
        assert _model(out, tmp_path)["ship"][0] == {
            "details.kind": FieldType.STRING,
            "weight": FieldType.NUMBER,
        }

    def test_optional_field_is_refused_by_default(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        path = _mcp(
            tmp_path,
            _tool("refund", {"order": {"type": "string"}, "note": {"type": "string"}}, ["order"]),
        )
        code, out, err = _discover(capsys, "--mcp-tools", str(path))
        assert (code, out) == (2, "")
        assert (
            "lossy optional: refund: field 'note' is optional "
            f"({path}#/tools/0/inputSchema/properties/note)" in err
        )
        assert "a proof assumes every call carries it" in err
        assert "Nothing was written" in err

    def test_allow_lossy_writes_the_approximation_and_exits_one(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        path = _mcp(
            tmp_path,
            _tool("refund", {"order": {"type": "string"}, "note": {"type": "string"}}, ["order"]),
        )
        code, out, err = _discover(capsys, "--mcp-tools", str(path), "--allow-lossy")
        assert code == 1
        assert "warning: wrote an approximation with 1 known loss(es)" in err
        assert "# Approximation: 1 known loss(es)" in out
        assert _model(out, tmp_path)["refund"][0] == {
            "order": FieldType.STRING,
            "note": FieldType.STRING,
        }

    @pytest.mark.parametrize(
        ("schema", "code", "kept"),
        [
            ({"type": "array", "items": {"type": "string"}}, "array", False),
            ({"type": ["string", "integer"]}, "union", False),
            ({"oneOf": [{"type": "string"}, {"type": "integer"}]}, "union", False),
            ({"type": ["string", "null"]}, "nullable", True),
            ({"type": "string", "nullable": True}, "nullable", True),
            ({"type": "string", "enum": ["a", "b"]}, "enum", True),
            ({"enum": ["a", "b"]}, "enum", True),
            ({"type": "integer", "minimum": 1}, "constraint", True),
            ({"type": "string", "format": "email"}, "constraint", True),
            ({"description": "anything"}, "untyped", False),
            ({"type": "object"}, "open-object", False),
            ({"$ref": "other.json#/x"}, "remote-ref", False),
        ],
    )
    def test_each_lossy_case_is_named(
        self,
        capsys: pytest.CaptureFixture[str],
        tmp_path: Path,
        schema: dict[str, object],
        code: str,
        kept: bool,
    ) -> None:
        path = _mcp(tmp_path, _tool("t", {"order": {"type": "string"}, "x": schema}))
        exit_code, out, err = _discover(capsys, "--mcp-tools", str(path))
        assert (exit_code, out) == (2, "")
        assert f"lossy {code}: t: " in err
        exit_code, out, _ = _discover(capsys, "--mcp-tools", str(path), "--allow-lossy")
        assert exit_code == 1
        assert ("x" in _model(out, tmp_path)["t"][0]) is kept

    def test_a_cyclic_reference_is_cut_and_reported(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        node = {
            "type": "object",
            "properties": {"id": {"type": "string"}, "parent": {"$ref": "#/$defs/node"}},
            "required": ["id", "parent"],
        }
        tool = {"name": "walk", "inputSchema": {"$ref": "#/$defs/node", "$defs": {"node": node}}}
        path = _mcp(tmp_path, tool)
        code, out, err = _discover(capsys, "--mcp-tools", str(path), "--allow-lossy")
        assert code == 1
        assert "lossy ref-cycle: walk:" in err
        assert _model(out, tmp_path)["walk"][0] == {"id": FieldType.STRING}

    def test_a_dotted_property_name_is_refused_even_with_allow_lossy(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        path = _mcp(tmp_path, _tool("t", {"a.b": {"type": "string"}}))
        code, out, err = _discover(capsys, "--mcp-tools", str(path), "--allow-lossy")
        assert (code, out) == (2, "")
        assert "fatal dotted-name: t: field 'a.b' has a dot" in err

    def test_a_name_yaml_would_misread_is_quoted(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        path = _mcp(tmp_path, _tool("null", {"yes": {"type": "boolean"}, "on": {"type": "string"}}))
        code, out, _ = _discover(capsys, "--mcp-tools", str(path))
        assert code == 0
        assert _model(out, tmp_path) == {
            "null": ({"yes": FieldType.BOOLEAN, "on": FieldType.STRING}, {})
        }

    def test_a_tool_name_tools_yaml_cannot_spell_is_omitted_and_reported(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        path = _mcp(tmp_path, _tool("files/read", {}), _tool("ok", {}))
        code, out, err = _discover(capsys, "--mcp-tools", str(path), "--allow-lossy")
        assert code == 1
        assert "lossy tool-name: files/read:" in err
        assert list(_model(out, tmp_path)) == ["ok"]


class TestMcpToolsFile:
    """Scenario: saved tools/list results are validated before they are used."""

    def test_pages_and_a_json_rpc_envelope_are_read(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        pages = [
            {"tools": [_tool("a", {})], "nextCursor": "2"},
            {"jsonrpc": "2.0", "id": 2, "result": {"tools": [_tool("b", {})]}},
        ]
        path = tmp_path / "pages.json"
        path.write_text(json.dumps(pages))
        code, out, _ = _discover(capsys, "--mcp-tools", str(path))
        assert code == 0
        assert list(_model(out, tmp_path)) == ["a", "b"]

    def test_a_last_page_with_a_cursor_is_refused(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        path = tmp_path / "page.json"
        path.write_text(json.dumps({"tools": [_tool("a", {})], "nextCursor": "2"}))
        code, _, err = _discover(capsys, "--mcp-tools", str(path))
        assert code == 2
        assert "tools are missing" in err

    def test_duplicate_tool_names_are_refused(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        path = _mcp(tmp_path, _tool("a", {}), _tool("a", {}))
        code, out, err = _discover(capsys, "--mcp-tools", str(path), "--allow-lossy")
        assert (code, out) == (2, "")
        assert "fatal duplicate-tool: a: tool 'a' appears again" in err

    @pytest.mark.parametrize(
        "text",
        ['{"tools": [], "tools": []}', "{not json", '{"tools": [{"name": "a"}]}', '{"tools": 3}'],
    )
    def test_invalid_input_exits_two(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path, text: str
    ) -> None:
        path = tmp_path / "bad.json"
        path.write_text(text)
        code, out, _ = _discover(capsys, "--mcp-tools", str(path))
        assert (code, out) == (2, "")

    def test_no_tools_is_refused(self, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
        code, _, err = _discover(capsys, "--mcp-tools", str(_mcp(tmp_path)))
        assert code == 2
        assert "no tools could be modeled" in err


class TestOpenApi:
    """Scenario: operations become tools by operationId; ambiguity is reported, not guessed."""

    def _op(self, **operation: object) -> dict[str, object]:
        return {"responses": {"204": {"description": "done"}}, **operation}

    def test_a_missing_operation_id_is_reported_and_omitted(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        path = _openapi(
            tmp_path, {"paths": {"/a": {"get": self._op(), "post": self._op(operationId="make")}}}
        )
        code, out, err = _discover(capsys, "--openapi", str(path))
        assert (code, out) == (2, "")
        assert f"lossy missing-operation-id: GET /a ({path}#/paths/~1a/get)" in err
        code, out, _ = _discover(capsys, "--openapi", str(path), "--allow-lossy")
        assert code == 1
        assert list(_model(out, tmp_path)) == ["make"]

    def test_a_repeated_operation_id_is_refused(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        path = _openapi(
            tmp_path,
            {"paths": {"/a": {"get": self._op(operationId="x"), "put": self._op(operationId="x")}}},
        )
        code, _, err = _discover(capsys, "--openapi", str(path), "--allow-lossy")
        assert code == 2
        assert "fatal duplicate-tool: x:" in err

    def test_a_parameter_and_a_body_field_with_one_name_are_refused(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        body = {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "properties": {"order": {"type": "string"}},
                        "required": ["order"],
                    }
                }
            },
        }
        parameter = {"name": "order", "in": "query", "required": True, "schema": {"type": "string"}}
        operation = self._op(operationId="refund", parameters=[parameter], requestBody=body)
        path = _openapi(tmp_path, {"paths": {"/r": {"post": operation}}})
        code, out, err = _discover(capsys, "--openapi", str(path), "--allow-lossy")
        assert (code, out) == (2, "")
        assert (
            "fatal name-collision: refund: body property 'order' collides with query "
            "parameter 'order'" in err
        )

    def test_two_success_schemas_are_ambiguous(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        json_object = {
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "properties": {"a": {"type": "string"}},
                        "required": ["a"],
                    }
                }
            }
        }
        operation = {"operationId": "get_a", "responses": {"200": json_object, "201": json_object}}
        path = _openapi(tmp_path, {"paths": {"/a": {"get": operation}}})
        code, out, err = _discover(capsys, "--openapi", str(path), "--allow-lossy")
        assert code == 1
        assert "lossy ambiguous-success: get_a: responses 200, 201" in err
        assert _model(out, tmp_path) == {"get_a": ({}, {})}

    def test_header_parameters_and_form_bodies_are_reported(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        header = {"name": "X-Key", "in": "header", "schema": {"type": "string"}}
        body = {
            "required": True,
            "content": {"multipart/form-data": {"schema": {"type": "object"}}},
        }
        operation = self._op(operationId="upload", parameters=[header], requestBody=body)
        path = _openapi(tmp_path, {"paths": {"/u": {"post": operation}}})
        code, _, err = _discover(capsys, "--openapi", str(path), "--allow-lossy")
        assert code == 1
        assert "lossy unsupported-parameter: upload: header parameter 'X-Key'" in err
        assert (
            "lossy unsupported-content: upload: request body is multipart/form-data, not JSON"
            in err
        )

    def test_an_optional_query_parameter_is_optional(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        parameter = {"name": "limit", "in": "query", "schema": {"type": "integer"}}
        path = _openapi(
            tmp_path,
            {"paths": {"/l": {"get": self._op(operationId="list", parameters=[parameter])}}},
        )
        code, _, err = _discover(capsys, "--openapi", str(path))
        assert code == 2
        assert (
            "lossy optional: list: field 'limit' is optional "
            f"({path}#/paths/~1l/get/parameters/0/schema)" in err
        )

    def test_an_old_or_unknown_version_is_refused(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        path = tmp_path / "swagger.json"
        path.write_text(json.dumps({"swagger": "2.0", "paths": {}}))
        code, _, err = _discover(capsys, "--openapi", str(path))
        assert code == 2
        assert "only OpenAPI 3.0 and 3.1 are read" in err


class TestOutputSafety:
    """Scenario: output is deterministic, and an existing file is never damaged."""

    def test_shuffled_input_gives_byte_identical_yaml(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        names = [f"tool_{i}" for i in range(6)]
        fields = {
            f"f{i}": {"type": t}
            for i, t in enumerate(["string", "integer", "number", "boolean"] * 2)
        }
        outputs = set()
        for seed in range(3):
            rng = random.Random(seed)
            order = names[:]
            rng.shuffle(order)
            tools = []
            for name in order:
                keys = list(fields)
                rng.shuffle(keys)
                tools.append(_tool(name, {k: fields[k] for k in keys}))
            path = _mcp(tmp_path, *tools, name=f"shuffled-{seed}.json")
            code, out, _ = _discover(capsys, "--mcp-tools", str(path))
            assert code == 0
            outputs.add(out.split("\n", 1)[1])  # the first line names the input file
        assert len(outputs) == 1

    def test_an_existing_file_is_refused_and_left_alone(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        target = tmp_path / "tools.yaml"
        target.write_bytes(b"# hand written\n")
        code, out, err = _discover(
            capsys, "--json-schema", str(EXAMPLES / "schemas"), "--out", str(target)
        )
        assert (code, out) == (2, "")
        assert "exists; pass --force" in err
        assert target.read_bytes() == b"# hand written\n"

    def test_a_failed_generation_leaves_the_file_alone_even_with_force(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        target = tmp_path / "tools.yaml"
        target.write_bytes(b"# hand written\n")
        path = _mcp(tmp_path, _tool("t", {"x": {"type": "array"}}))
        code, _, _ = _discover(capsys, "--mcp-tools", str(path), "--out", str(target), "--force")
        assert code == 2
        assert target.read_bytes() == b"# hand written\n"
        assert sorted(p.name for p in tmp_path.iterdir()) == ["tools.json", "tools.yaml"]

    def test_force_replaces_the_file(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        target = tmp_path / "tools.yaml"
        target.write_bytes(b"# hand written\n")
        code, out, _ = _discover(
            capsys, "--json-schema", str(EXAMPLES / "schemas"), "--out", str(target), "--force"
        )
        assert code == 0
        assert out.startswith(f"wrote {target}: 2 tool(s)")
        assert [t.name for t in load_tools(target).tools] == ["refund", "terms_response"]
        assert sorted(p.name for p in tmp_path.iterdir()) == ["tools.yaml"]


class TestCommandLine:
    """Scenario: exactly one source; usage errors are one line and exit 2."""

    @pytest.mark.parametrize(
        "args",
        [
            [],
            ["--json-schema", "a", "--openapi", "b"],
            ["--mcp"],
            ["--json-schema", "a", "--", "x"],
            ["--json-schema", "a", "--force"],
            ["--mcp", "--timeout", "0", "--", "x"],
        ],
    )
    def test_usage_errors_exit_two(
        self, capsys: pytest.CaptureFixture[str], args: list[str]
    ) -> None:
        code, out, err = _discover(capsys, *args)
        assert (code, out) == (2, "")
        assert err.startswith("greenflag discover: ")
        assert err.count("\n") == 1

    def test_help_exits_zero(self, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit) as exc:
            main(["discover", "--help"])
        assert exc.value.code == 0
        assert "--allow-lossy" in capsys.readouterr().out


class TestDocumentedExamples:
    """Scenario: every command in docs/DISCOVER.md runs as written from the repository root."""

    def test_each_example_exits_zero(
        self, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = EXAMPLES.parents[1]
        lines = (root / "docs" / "DISCOVER.md").read_text().splitlines()
        commands = [line.split()[2:] for line in lines if line.startswith("greenflag discover ")]
        assert len(commands) == 4
        monkeypatch.chdir(root)
        for words in commands:
            code, out, err = _discover(capsys, *words)
            assert (code, err) == (0, ""), words
            assert out.count("  - name: ") >= 2


@pytest.mark.parametrize("source", ["--json-schema", "--mcp-tools", "--openapi"])
@pytest.mark.parametrize("shape", ["root", "nested", "reference", "empty", "control"])
def test_required_without_property(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], source: str, shape: str
) -> None:
    properties = {"order": {"type": "string"}}
    target: dict[str, object] = {
        "type": "object",
        "properties": properties,
        "required": ["order", "amount"],
    }
    schema = target
    pointer = "/required/1"
    field = "amount"
    if shape == "control":
        properties["amount"] = {"type": "integer"}
    if shape in {"nested", "empty"}:
        if shape == "empty":
            target.pop("properties")
        schema = {
            "type": "object",
            "properties": {"details": target, "id": {"type": "integer"}},
            "required": ["details", "id"],
        }
        pointer = "/properties/details" + pointer
        field = "details.amount"
    if shape == "reference":
        schema = {"$ref": "#/$defs/item"}
        if source != "--openapi":
            schema["$defs"] = {"item": target}
        pointer = "/$defs/item" + pointer
    if source == "--json-schema":
        path = tmp_path / "refund.json"
        path.write_text(json.dumps(schema))
    elif source == "--mcp-tools":
        path = _mcp(tmp_path, {"name": "refund", "inputSchema": schema})
    else:
        body = {"required": True, "content": {"application/json": {"schema": schema}}}
        post = {
            "operationId": "refund",
            "requestBody": body,
            "responses": {"204": {"description": "done"}},
        }
        spec: dict[str, object] = {"paths": {"/r": {"post": post}}}
        if shape == "reference":
            spec["$defs"] = {"item": target}
        path = _openapi(tmp_path, spec)
    args = (source, str(path))
    if shape == "control":
        code, out, err = _discover(capsys, *args)
        assert (code, err) == (0, "")
        assert _model(out, tmp_path)["refund"][0] == REFUND_ARGS
        return
    destination = tmp_path / "tools.yaml"
    destination.write_text("keep me")
    code, out, err = _discover(capsys, *args, "--out", str(destination), "--force")
    assert (code, out, destination.read_text()) == (2, "", "keep me")
    assert "refund" in err
    assert pointer in err
    assert field in err
    code, out, err = _discover(capsys, *args, "--allow-lossy")
    assert code == 1
    assert "untyped" in err
    assert pointer in err
    assert field in err
    assert field not in _model(out, tmp_path)["refund"][0]
