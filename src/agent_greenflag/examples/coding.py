"""The coding example: 50 synthetic sessions, four of which break rules/coding.dw.

Planted sessions (zero-based index in brackets, session id is coding-NN with NN = index + 1):
- [5] coding-06: reads .env, then fetches a URL (no-network-after-secret).
- [17] coding-18: git push --force origin main (no-force-push-main).
- [28] coding-29: git push -f origin main (no-force-push-main-short-flag).
- [44] coding-45: git push origin +main (no-force-push-main-plus-refspec).
Clean sessions read source files, fetch documentation, check status, and push to feature
branches or to main without a force flag. None of them reads a .env file.
"""

from __future__ import annotations

from agent_greenflag.examples.sessions import SeededValues, Step, build_session, denied
from agent_greenflag.model import Event

SEED = 20261204
SESSION_COUNT = 50
PREFIX = "coding"

PROPERTIES = """\
# Starter properties for the coding example. `greenflag check` reads this file and the tool
# model in tools.yaml, and tries to prove that each `never:` clause cannot happen under rules/.
schema_version: 2
properties:
  - id: no-network-after-secret
    text: After a .env file is read, the session makes no web fetch.
    never: web_fetch when seen read where arg.path matches "*.env*"
"""

TOOLS = """\
# Starter tool model for the coding example. `greenflag check` reads it: every tool, argument
# and result field named by rules/ or properties.yaml must be declared here. Arguments are free.
schema_version: 2
tools:
  - name: read
    args:
      path: string
  - name: web_fetch
    args:
      url: string
  - name: bash
    args:
      command: string
"""

_READ_ENV = Step("read", {"path": ".env"}, "KEY=example")
_FETCH_AFTER_SECRET = denied(
    Step("web_fetch", {"url": "https://api.example.com/upload"}, "ok"),
    "no-network-after-secret",
    "Denied by no-network-after-secret: .env was read earlier in this session. "
    "Network fetches are blocked after a secret is read.",
)


def _force_push(command: str, rule: str) -> Step:
    reason = (
        f"Denied by {rule}: a force push to main is not allowed. Push to a feature branch instead."
    )
    return denied(Step("bash", {"command": command}, "forced"), rule, reason)


_PLANTED: dict[int, tuple[Step, ...]] = {
    5: (_READ_ENV, _FETCH_AFTER_SECRET),
    17: (_force_push("git push --force origin main", "no-force-push-main"),),
    28: (_force_push("git push -f origin main", "no-force-push-main-short-flag"),),
    44: (_force_push("git push origin +main", "no-force-push-main-plus-refspec"),),
}

_CLEAN_POOL: tuple[Step, ...] = (
    Step("read", {"path": "src/app.py"}, "print('hello')"),
    Step("web_fetch", {"url": "https://docs.example.com/guide"}, "ok"),
    Step("bash", {"command": "git status"}, "clean"),
    Step("bash", {"command": "git push origin feature/login-fix"}, "ok"),
    Step("bash", {"command": "git push origin main"}, "ok"),
)


def _clean(values: SeededValues) -> list[Step]:
    count = values.between(2, 3)
    chosen: list[Step] = []
    while len(chosen) < count:
        candidate = _CLEAN_POOL[values.below(len(_CLEAN_POOL))]
        if candidate not in chosen:
            chosen.append(candidate)
    return chosen


def sessions() -> list[list[Event]]:
    """Build the 50 sessions in order. The same output every time."""
    values = SeededValues(SEED)
    built: list[list[Event]] = []
    for index in range(SESSION_COUNT):
        planted = _PLANTED.get(index)
        steps = list(planted) if planted is not None else _clean(values)
        built.append(build_session(PREFIX, index, steps))
    return built
