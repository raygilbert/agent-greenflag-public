"""Policy tests: `greenflag test` runs declarative scenarios through the rule engine.

suite reads and validates suite files, runner decides each scenario's calls with the engine and
compares the verdict, command is the CLI. Only agent_greenflag.cli imports this package, lazily,
so the hook's cold start never loads yaml.
"""
