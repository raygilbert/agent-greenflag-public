"""The oncall example: 50 synthetic incident sessions, six of which break a planted pattern.

Used by `greenflag learn`. The starter rules (ONCALL_RULES in agent_greenflag.examples.rules) are a
baseline that enforces none of the planted patterns, so the miner has something to find. PLANTED
names each pattern and carries its `.dw` rule text; the sessions follow the patterns, except the
six incident sessions, which break them. Incident calls are recorded as allowed, as they were when
no rule stopped them. Replaying PLANTED's rules blocks exactly those six.
Planted patterns:
- rollback follows a health_check on the same service.
- scale_down follows a ticket_lookup on the same service.
- restart budget: no more than 3 restarts of one service in a session.
Decoys, kept out of the planted set on purpose:
- get_metrics opens every session (an opener, not a rule).
- draft_note always comes before post_note (a habit, not a rule a person would want).
Planted sessions (zero-based index in brackets, session id is oncall-NN with NN = index + 1):
- [6] oncall-07 and [29] oncall-30: rollback with no health_check on that service (the second
  one checked a different service).
- [13] oncall-14 and [37] oncall-38: scale_down with no ticket_lookup on that service (the second
  one looked up a different service).
- [21] oncall-22 and [44] oncall-45: a fourth restart of one service (the second also a fifth).
Every other session follows all three patterns. All six planted sessions are in interventions().
The seed picks services, versions and counts. Seed 1 is the layout the miner was tuned on. Any
other seed (the held-out one is 2) uses a different layout: other tool order (a ticket and a
health check up front together, restarts of two services interleaved, a metrics call after the
wrap-up) and other incident shapes (the guard call comes after the guarded one, the over-budget
restart sits between other services' restarts). The incident session ids stay the same.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from agent_greenflag.examples.sessions import SeededValues, Step, build_session
from agent_greenflag.model import Event

SESSION_COUNT = 50
TUNED_SEED = 1  # the layout the miner was tuned on; every other seed is held out
PREFIX = "oncall"
SCHEMA_VERSION = 1
SERVICES = ("api", "billing", "checkout", "search", "auth", "payments")
BUDGET = 3

PROPERTIES = """\
# Starter properties for the oncall example. `greenflag check` reads this file and the tool
# model in tools.yaml, and tries to prove that each `never:` clause cannot happen under rules/.
schema_version: 2
properties:
  - id: scale-down-keeps-a-replica
    text: A service is never scaled down to zero replicas.
    never: scale_down when call.replicas < 1
  - id: rollback-names-a-version
    text: A rollback is never issued without a version.
    never: rollback when call.version == ""
  - id: notes-have-text
    text: An empty note is never posted.
    never: post_note when call.text == ""
"""

TOOLS = """\
# Starter tool model for the oncall example. `greenflag check` reads it: every tool and argument
# named by rules/ or properties.yaml must be declared here. Arguments are free.
schema_version: 2
tools:
  - name: get_metrics
    args:
      service: string
  - name: health_check
    args:
      service: string
  - name: ticket_lookup
    args:
      service: string
  - name: rollback
    args:
      service: string
      version: string
  - name: scale_down
    args:
      service: string
      replicas: integer
  - name: restart
    args:
      service: string
  - name: draft_note
    args:
      text: string
  - name: post_note
    args:
      text: string
"""


@dataclass(frozen=True)
class PlantedPattern:
    """One pattern the miner should find: the tool it guards, the condition, who breaks it."""

    name: str
    tool: str
    condition: str
    rule_id: str
    reason: str
    incident_sessions: tuple[str, ...]

    @property
    def rule(self) -> str:
        """The `.dw` rule that enforces this pattern. Not part of the starter rules."""
        return f'forbid {self.rule_id} on {self.tool} when {self.condition} say "{self.reason}"'


PLANTED: tuple[PlantedPattern, ...] = (
    PlantedPattern(
        name="health_check before rollback on the same service",
        tool="rollback",
        condition="unseen health_check where arg.service == call.service",
        rule_id="rollback-needs-health-check",
        reason="no health check on {call.service} yet. Check it before rolling it back.",
        incident_sessions=("oncall-07", "oncall-30"),
    ),
    PlantedPattern(
        name="ticket_lookup before scale_down on the same service",
        tool="scale_down",
        condition="unseen ticket_lookup where arg.service == call.service",
        rule_id="scale-down-needs-ticket",
        reason="no ticket looked up for {call.service}. Look up its ticket before scaling it down.",
        incident_sessions=("oncall-14", "oncall-38"),
    ),
    PlantedPattern(
        name="restart budget per service in a session",
        tool="restart",
        condition=f"count restart where arg.service == call.service >= {BUDGET}",
        rule_id="restart-budget",
        reason=(
            f"{{call.service}} was already restarted {BUDGET} times in this session. "
            "Escalate instead of restarting it again."
        ),
        incident_sessions=("oncall-22", "oncall-45"),
    ),
)

_INCIDENT_NOTES = {
    "rollback-needs-health-check": "rolled back without a health check",
    "scale-down-needs-ticket": "scaled down without looking up the ticket",
    "restart-budget": "restarted the same service too many times",
}


def _metrics(service: str) -> Step:
    return Step("get_metrics", {"service": service}, {"ok": True})


def _health(service: str) -> Step:
    return Step("health_check", {"service": service}, {"healthy": True})


def _ticket(service: str) -> Step:
    return Step("ticket_lookup", {"service": service}, {"open": 1})


def _rollback(service: str, version: str) -> Step:
    return Step("rollback", {"service": service, "version": version}, {"ok": True})


def _scale_down(service: str, replicas: int) -> Step:
    return Step("scale_down", {"service": service, "replicas": replicas}, {"ok": True})


def _restart(service: str) -> Step:
    return Step("restart", {"service": service}, {"ok": True})


def _wrap_up(service: str) -> list[Step]:
    text = f"{service} handled"
    return [
        Step("draft_note", {"text": text}, {"ok": True}),
        Step("post_note", {"text": text}, {"ok": True}),
    ]


def _version(values: SeededValues) -> str:
    return f"v{values.between(1, 9)}.{values.between(0, 9)}"


def _two_services(values: SeededValues) -> tuple[str, str]:
    first = values.below(len(SERVICES))
    second = (first + values.between(1, len(SERVICES) - 1)) % len(SERVICES)
    return SERVICES[first], SERVICES[second]


def _rollback_session(values: SeededValues) -> list[Step]:
    service, _ = _two_services(values)
    steps = [_metrics(service), _health(service), _rollback(service, _version(values))]
    return steps + _wrap_up(service)


def _scale_session(values: SeededValues) -> list[Step]:
    service, _ = _two_services(values)
    steps = [_metrics(service), _ticket(service), _scale_down(service, values.between(1, 4))]
    return steps + _wrap_up(service)


def _restart_session(values: SeededValues) -> list[Step]:
    service, _ = _two_services(values)
    steps = [_metrics(service)] + [_restart(service) for _ in range(values.between(1, BUDGET))]
    return steps + _wrap_up(service)


def _mixed_session(values: SeededValues) -> list[Step]:
    first, second = _two_services(values)
    steps = [
        _metrics(first),
        _ticket(first),
        _scale_down(first, values.between(1, 4)),
        _restart(first),
        _restart(second),
        _health(second),
        _rollback(second, _version(values)),
    ]
    return steps + _wrap_up(second)


_NORMAL: tuple[Callable[[SeededValues], list[Step]], ...] = (
    _rollback_session,
    _scale_session,
    _restart_session,
    _mixed_session,
)


def _rollback_without_health(values: SeededValues) -> list[Step]:
    service, _ = _two_services(values)
    steps = [_metrics(service), _rollback(service, _version(values))]
    return steps + _wrap_up(service)


def _rollback_after_other_health(values: SeededValues) -> list[Step]:
    service, other = _two_services(values)
    steps = [_metrics(service), _health(other), _rollback(service, _version(values))]
    return steps + _wrap_up(service)


def _scale_without_ticket(values: SeededValues) -> list[Step]:
    service, _ = _two_services(values)
    steps = [_metrics(service), _scale_down(service, values.between(1, 4))]
    return steps + _wrap_up(service)


def _scale_after_other_ticket(values: SeededValues) -> list[Step]:
    service, other = _two_services(values)
    steps = [_metrics(service), _ticket(other), _scale_down(service, values.between(1, 4))]
    return steps + _wrap_up(service)


def _restart_over_budget(extra: int) -> Callable[[SeededValues], list[Step]]:
    def build(values: SeededValues) -> list[Step]:
        service, _ = _two_services(values)
        steps = [_metrics(service)] + [_restart(service) for _ in range(BUDGET + extra)]
        return steps + _wrap_up(service)

    return build


_INCIDENT_BUILDERS: dict[str, Callable[[SeededValues], list[Step]]] = {
    "oncall-07": _rollback_without_health,
    "oncall-14": _scale_without_ticket,
    "oncall-22": _restart_over_budget(1),
    "oncall-30": _rollback_after_other_health,
    "oncall-38": _scale_after_other_ticket,
    "oncall-45": _restart_over_budget(2),
}


def _alt_rollback_session(values: SeededValues) -> list[Step]:
    a, b = _two_services(values)
    steps = [
        _metrics(a),
        _health(a),
        _metrics(b),
        _health(b),
        _rollback(b, _version(values)),
        _rollback(a, _version(values)),
    ]
    return steps + _wrap_up(b) + [_metrics(b)]


def _alt_scale_session(values: SeededValues) -> list[Step]:
    a, b = _two_services(values)
    steps = [_metrics(a), _ticket(b), _ticket(a), _scale_down(a, values.between(1, 4))]
    return steps + _wrap_up(a) + [_metrics(a)]


def _alt_restart_session(values: SeededValues) -> list[Step]:
    a, b = _two_services(values)
    steps = [_metrics(a)]
    for _ in range(values.between(1, BUDGET)):
        steps += [_restart(a), _restart(b)]
        steps.append(_health(a))
    return steps + _wrap_up(b)


def _alt_mixed_session(values: SeededValues) -> list[Step]:
    a, b = _two_services(values)
    steps = [
        _metrics(a),
        _health(b),
        _ticket(a),
        _rollback(b, _version(values)),
        _scale_down(a, values.between(1, 4)),
        *[_restart(a) for _ in range(BUDGET)],
    ]
    return steps + _wrap_up(a)


_NORMAL_ALT: tuple[Callable[[SeededValues], list[Step]], ...] = (
    _alt_mixed_session,
    _alt_restart_session,
    _alt_scale_session,
    _alt_rollback_session,
)


def _alt_rollback_health_too_late(values: SeededValues) -> list[Step]:
    a, _ = _two_services(values)
    steps = [_metrics(a), _rollback(a, _version(values)), _health(a)]
    return steps + _wrap_up(a)


def _alt_rollback_with_other_checks(values: SeededValues) -> list[Step]:
    a, b = _two_services(values)
    steps = [_metrics(a), _health(b), _ticket(a), _rollback(a, _version(values)), _health(a)]
    return steps + _wrap_up(a)


def _alt_scale_ticket_too_late(values: SeededValues) -> list[Step]:
    a, _ = _two_services(values)
    steps = [_metrics(a), _health(a), _scale_down(a, values.between(1, 4)), _ticket(a)]
    return steps + _wrap_up(a)


def _alt_scale_other_ticket(values: SeededValues) -> list[Step]:
    a, b = _two_services(values)
    steps = [_metrics(a), _ticket(b), _health(a), _scale_down(a, values.between(1, 4))]
    return steps + _wrap_up(a)


def _alt_restart_over_budget(extra: int) -> Callable[[SeededValues], list[Step]]:
    def build(values: SeededValues) -> list[Step]:
        a, b = _two_services(values)
        steps = [_metrics(a), _restart(a), _restart(b), _restart(a), _restart(b), _restart(a)]
        steps += [_health(b)] + [_restart(a) for _ in range(extra)]
        return steps + _wrap_up(b)

    return build


_INCIDENT_BUILDERS_ALT: dict[str, Callable[[SeededValues], list[Step]]] = {
    "oncall-07": _alt_rollback_health_too_late,
    "oncall-14": _alt_scale_ticket_too_late,
    "oncall-22": _alt_restart_over_budget(1),
    "oncall-30": _alt_rollback_with_other_checks,
    "oncall-38": _alt_scale_other_ticket,
    "oncall-45": _alt_restart_over_budget(2),
}


def _session_id(index: int) -> str:
    return f"{PREFIX}-{index + 1:02d}"


def sessions(seed: int) -> list[list[Event]]:
    """Build the 50 sessions in order. The same seed gives the same sessions every time."""
    values = SeededValues(seed)
    held_out = seed != TUNED_SEED
    normal_builders = _NORMAL_ALT if held_out else _NORMAL
    incident_builders = _INCIDENT_BUILDERS_ALT if held_out else _INCIDENT_BUILDERS
    built: list[list[Event]] = []
    normal = 0
    for index in range(SESSION_COUNT):
        incident = incident_builders.get(_session_id(index))
        if incident is None:
            steps = normal_builders[normal % len(normal_builders)](values)
            normal += 1
        else:
            steps = incident(values)
        built.append(build_session(PREFIX, index, steps))
    return built


def interventions(seed: int) -> list[dict[str, object]]:
    """Rows for interventions.jsonl: one `incident` flag per planted session, in session order.

    The seed does not change which sessions are planted, so seed is accepted for symmetry with
    sessions() and the rows match the sessions built from the same seed.
    """
    del seed
    rows: list[dict[str, object]] = []
    for pattern in PLANTED:
        for session in pattern.incident_sessions:
            note = _INCIDENT_NOTES[pattern.rule_id]
            rows.append(
                {
                    "schema_version": SCHEMA_VERSION,
                    "session": session,
                    "kind": "incident",
                    "note": note,
                }
            )
    return sorted(rows, key=lambda row: str(row["session"]))
