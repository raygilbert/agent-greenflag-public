"""`greenflag discover`: generate a reviewable tools.yaml from existing tool definitions.

Sources: a JSON Schema file or folder (one tool's arguments per file), a saved MCP tools/list
result, a local OpenAPI 3.0 or 3.1 document, or a live MCP server started from an explicit stdio
command. Every source becomes a list of SourceTool and goes through one mapping (schema.py), one
set of diagnostics (diagnostics.py) and one writer that validates with the production tools.yaml
loader before anything is published (output.py). command.py holds the CLI and the exit codes.

Nothing here invents a business guarantee: generated models never have `ensures`.
"""
