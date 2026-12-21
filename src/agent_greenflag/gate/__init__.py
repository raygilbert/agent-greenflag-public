"""Gate: decide each tool call against the rules before it runs.

The names in __all__ are agent-greenflag's stable Python interface. They keep their meaning across
releases with the same major version from 0.2.0 on; any other module or name may change. Start with
agent_greenflag.gate.library, which explains the two ways to keep a session's history.

    from agent_greenflag.gate import SessionGate, load_rules

    gate = SessionGate(load_rules("rules/"), traces="traces/")
    verdict = gate.decide("session-1", {"tool": "bash", "args": {"command": "ls"}})
    if verdict.allowed:
        result = run_the_tool()
        gate.record_result("session-1", {"tool": "bash", "args": {"command": "ls"}}, result)
    else:
        print(verdict.reason)

load_rules takes several paths to layer rule packs. read_events and write_events read and write the
trace files that replay, learn and mark use, so a Gate caller that keeps its own history can export
it for them.
"""

from agent_greenflag.engine import RuleEngine
from agent_greenflag.gate.core import Gate, GateInputError
from agent_greenflag.gate.library import (
    ResultNotRecordedError,
    SessionGate,
    load_rules,
    rules_from_text,
)
from agent_greenflag.model import Call, Event, Verdict
from agent_greenflag.traces import TraceFormatError, read_events, write_events
from agent_greenflag.workspace import RuleLoadError

__all__ = (
    "Call",
    "Event",
    "Gate",
    "GateInputError",
    "ResultNotRecordedError",
    "RuleEngine",
    "RuleLoadError",
    "SessionGate",
    "TraceFormatError",
    "Verdict",
    "load_rules",
    "read_events",
    "rules_from_text",
    "write_events",
)
