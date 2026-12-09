"""Example gates: the refund and coding examples, built from `.dw` rule text on the gate core.

This module is the composition root for the examples. It is allowed to import agent_greenflag.gate
(see tests/test_architecture.py, rule 1).

Known gap, coding rules: the `.dw` grammar has no `or`, and rule ids must be unique. A force
push is therefore covered by several rules, one per spelling. The globs are widened so one
command usually fires one rule. Overlap is avoided on the table in tests/test_gate_core.py.

Refspec spellings (`HEAD:main`, `refs/heads/main`, `+main`) and extra spacing or `git -C <dir>`
and `git -c k=v` options are covered: the gate normalizes the command first (tool_mapping).

Still uncovered by the coding rules (the README limits must state these):
- shell wrappers, aliases, chained commands, and `git` invoked through another command
- a quoted ref that names main, e.g. `git push --force origin 'main'`, `"main"`, or `HEAD:'main'`
- combined short flags where `-f` is not first, e.g. `git push -uf origin main`
- deleting main, which needs no force flag: `git push origin :main`, `git push origin --delete main`
"""

from __future__ import annotations

from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.examples.rules import CODING_RULES, REFUND_RULES
from agent_greenflag.gate.core import Gate
from agent_greenflag.rules import parse_rules

__all__ = ("CODING_RULES", "REFUND_RULES", "coding_gate", "refund_gate")


def refund_gate() -> Gate:
    """A gate enforcing the refund example's rules."""
    return Gate(BuiltinEngine(parse_rules(REFUND_RULES, source="refunds")))


def coding_gate() -> Gate:
    """A gate enforcing the coding example's rules."""
    return Gate(BuiltinEngine(parse_rules(CODING_RULES, source="coding")))
