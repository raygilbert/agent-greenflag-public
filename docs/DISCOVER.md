# Generating tools.yaml with `greenflag discover`

`greenflag check` proves properties under a model of your tools (`tools.yaml`). If your tools already have schemas, `greenflag discover` writes that model for you and tells you exactly what it could not carry over, before you rely on a proof made with it.

It reads one source per run, writes YAML to stdout (or `--out FILE`) and puts every diagnostic on stderr. It never invents a business fact: the output has no `ensures`, and nothing is inferred from descriptions.

## Sources

The first three examples run from the root of this repository against the files in `examples/discover/`, which model the same two refund tools in each format.

### JSON Schema files

One file holds one tool's arguments; the tool is named for the file (`refund.json` is `refund`). Pass a file, or a folder to read every `*.json` directly inside it. A JSON Schema file carries no result.

```sh
greenflag discover --json-schema examples/discover/schemas/
```

### A saved MCP tools/list result

The `result` of a tools/list call, the whole JSON-RPC response, or a JSON list of pages (one per call, in order). `inputSchema` gives the arguments and `outputSchema`, when present, the result. A last page that still has a `nextCursor` is refused, since tools would be missing.

```sh
greenflag discover --mcp-tools examples/discover/mcp-tools.json
```

### OpenAPI 3.0 or 3.1

A local JSON or YAML document. Each operation with an `operationId` is one tool of that name.

- Arguments: path and query parameters (path parameters are always required), then the top-level properties of an `application/json` (or `+json`) request body. A parameter and a body property with the same name are refused.
- Result: the JSON schema of the success response, when exactly one `2XX` or `2xx` response has one. None means no result. Two or more are reported as ambiguous and the result is left out.
- `$ref` is followed inside the document, with cycle detection. Remote references are never fetched.

```sh
greenflag discover --openapi examples/discover/openapi.yaml
```

### A live MCP server

`--mcp` starts the command after `--` as a stdio MCP server, exactly as given (no shell), sends `initialize`, lists the tools through every page and stops it. It never sends `tools/call`. One `--timeout` (default 30 seconds) covers the whole exchange, each reply line may be at most 4 MiB and at most 100 pages are read. A reply that is not JSON, an error answer, a repeated cursor, an early exit or the timeout ends the run with exit 2. The server's stderr is not shown. For your own server use `greenflag discover --mcp -- python server.py` from the directory containing the server. That interpreter needs the server dependencies.

To try live discovery in any empty directory, start the bundled sample server with the command below. It runs under Greenflag’s interpreter even when Python is absent from PATH. Expect YAML containing `echo` and `refund`.

```sh
greenflag discover --demo
```

## Exit codes and writing

| Exit | Meaning |
| --- | --- |
| 0 | Written. No known loss within the mappings below. |
| 1 | Written with `--allow-lossy`: an approximation. Each loss is on stderr. |
| 2 | Nothing written: a known loss without `--allow-lossy`, a refused case, invalid input, a transport error, or an existing `--out` without `--force`. |

The YAML is checked with the same loader `check` uses before anything is published. Tools and fields are sorted by name, so the same definitions give the same bytes in any order. `--out` refuses an existing file unless `--force` is given, writes through a temporary file in the same folder and replaces atomically, so a failed run leaves an existing file byte for byte as it was.

Regenerating replaces the whole file, manual edits included. Keep anything you add by hand (`ensures` facts, extra tools) in a separate file of your own until merging is supported, and copy it in after generating.

## Mappings

| Source construct | Result | Code |
| --- | --- | --- |
| `string`, `integer`, `number`, `boolean`; `["integer", "number"]` | exact: the same type | |
| object with declared properties | exact: each leaf as a dotted name (`details.kind`) | |
| required argument or result field | exact | |
| `$ref` inside the document, `allOf` with one schema | followed | |
| `title`, `description`, `default`, `examples`, `deprecated`, `readOnly`, `writeOnly`, `$defs`, `x-` extensions | ignored: they do not constrain a value | |
| optional field (not in `required`, optional parameter or body) | lossy, kept: a proof assumes it is always present | `optional` |
| `null` in `type`, `nullable: true` | lossy, kept without null | `nullable` |
| `enum`, `const` | lossy, kept as the base type | `enum` |
| ranges, lengths, `pattern`, `format`, `additionalProperties` and any other constraint | lossy, kept as the base type | `constraint` |
| array | lossy, omitted | `array` |
| several types, `oneOf`, `anyOf`, `allOf` of several, `not`, `if` | lossy, omitted | `union` |
| no type, `true`, `{}`, only `null` | lossy, omitted | `untyped` |
| object field without declared properties | lossy, omitted | `open-object` |
| reference outside the document | lossy, omitted, never fetched | `remote-ref` |
| reference that leads back to itself | lossy, omitted where it repeats | `ref-cycle` |
| field name with characters tools.yaml cannot spell | lossy, omitted | `field-name` |
| more than 8 levels of nesting | lossy, omitted | `too-deep` |
| tool name with characters tools.yaml cannot spell | lossy, tool omitted | `tool-name` |
| OpenAPI operation without `operationId` | lossy, operation omitted | `missing-operation-id` |
| OpenAPI header or cookie parameter, parameter without `schema` | lossy, omitted | `unsupported-parameter` |
| OpenAPI body or success response with no JSON media type | lossy, omitted | `unsupported-content` |
| OpenAPI with two or more JSON success responses | lossy, result omitted | `ambiguous-success` |
| OpenAPI success response that is not an object | lossy, result omitted | `result-not-object` |
| property name with a dot | refused: tools.yaml reads a dot as nesting | `dotted-name` |
| parameter and body property with one name | refused | `name-collision` |
| tool name repeated | refused | `duplicate-tool` |
| source of the wrong shape (bad `$ref`, `inputSchema` missing, not an object) | refused | `invalid` |

A diagnostic line names the severity, the code, the tool, what was found, where (the file and a JSON pointer) and the consequence:

```
lossy optional: refund: field 'note' is optional (tools.json#/tools/0/inputSchema/properties/note). Declared as always present: a proof assumes every call carries it.
```

## Not covered yet

Remote MCP transports, authenticated API access, watching for drift, generating rules, and merging a generated model with a hand-written one.
