"""`greenflag review`: list open proposals, approve one, or reject one.

`review` lists what nobody has decided yet, one id per line. `review approve ID` re-verifies the
proposal against the current rules, properties and traces, appends the decision to
proposals/decisions.jsonl, and only then writes the rule to rules/learned.dw. The decision comes
first so a person's yes is never lost; if the rule write then fails, the list shows the proposal
as "approved, not applied" and approving it again retries the write. `review reject ID` records
the decision and nothing else. Who decided is `--by NAME`, else the OS login. When is UTC from an
injectable clock.

Exit 0 on success (also "already approved"), 2 when review cannot run. Proposal files and the
--by value are untrusted, so everything echoed goes through clean_text or display_value. The
prover is reached only through learn.verify (tests/test_architecture.py rule 5).
"""

from __future__ import annotations

import argparse
import getpass
import math
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from agent_greenflag.engine.builtin import clean_text, display_value, is_unsafe_char
from agent_greenflag.learn.interventions import InterventionsError, incident_sessions
from agent_greenflag.learn.proposals import (
    MAX_WHO_CHARS,
    Decision,
    Proposal,
    ProposalsError,
    Verdict,
    decide_once,
    decision_state,
    new_decision,
    precedence_note,
    proposal_digest,
    read_decisions,
    read_proposals,
    renamed_rule,
    utc_now,
    verdicts_from,
)
from agent_greenflag.learn.verify import (
    ALREADY_ENFORCED,
    DEFAULT_DEPTH,
    DEFAULT_TIMEOUT_SECONDS,
    DUPLICATE_ID,
    InputsError,
    load_verify_inputs,
    verify_rule,
)
from agent_greenflag.replay import ReplayError, read_sessions
from agent_greenflag.rules import parse_rules, rule_id_key
from agent_greenflag.workspace import (
    DEFAULT_RULES,
    LEARNED_RULES_FILE,
    AlreadyPresentError,
    LearnedRuleError,
    RuleLoadError,
    add_learned_rule,
    load_rule_files,
    rules_digest,
)

OK_EXIT = 0
ERROR_EXIT = 2
MIN_DEPTH = 1
MAX_DEPTH = 32
DEFAULT_TRACES_ARG = "traces"
DEFAULT_PROPERTIES = Path("properties.yaml")
DEFAULT_TOOLS = Path("tools.yaml")
NO_PROPOSALS = "No proposals. Run greenflag learn on your traces folder first (default traces/)"
# Verify reasons that mean the rule files moved on after learn wrote the proposal.
RULES_CHANGED_REASONS = frozenset({ALREADY_ENFORCED, DUPLICATE_ID})
STALE_PROPOSAL = f"rules changed since this proposal, re-run greenflag learn {DEFAULT_TRACES_ARG}/"


class ReviewError(Exception):
    """Review cannot run. The message is the one stderr line, without the command prefix."""


class StaleProposalError(ReviewError):
    """The rule files changed after learn wrote the proposal. Printed as is, with no prefix."""


APPROVE_HINT = "Approve with: greenflag review approve ID --by NAME"


def run_review(
    argv: Sequence[str],
    clock: Callable[[], str] = utc_now,
    login: Callable[[], str] = getpass.getuser,
) -> int:
    """Run `greenflag review` with the arguments after `review`. Returns the exit code.

    clock stamps a decision and login names who when --by is absent; tests replace both.
    """
    parsed = _parser().parse_args(list(argv))
    try:
        return _review(parsed, clock, login)
    except StaleProposalError as err:
        print(clean_text(str(err)), file=sys.stderr)
    except (
        ReviewError,
        RuleLoadError,
        ReplayError,
        InputsError,
        InterventionsError,
        ProposalsError,
    ) as err:
        _fail(str(err))
    except LearnedRuleError as err:
        _fail(f"decision recorded but the rule was not written: {err}")
    except Exception as err:  # never a traceback
        _fail(f"unexpected error {type(err).__name__}")
    return ERROR_EXIT


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="greenflag review",
        allow_abbrev=False,
        description="List, approve or reject the proposals learn wrote.",
    )
    parser.add_argument("--rules", default=str(DEFAULT_RULES), help="the rules folder")
    steps = parser.add_subparsers(dest="action", metavar="{approve,reject}")
    for name, summary in (("approve", "approve a proposal"), ("reject", "reject a proposal")):
        step = steps.add_parser(name, help=summary, allow_abbrev=False)
        step.add_argument("proposal_id", metavar="ID", help="a proposal id from `greenflag review`")
        step.add_argument("--by", default=None, help="who decided (default: the OS login)")
        step.add_argument(
            "--rules", default=argparse.SUPPRESS, help="the rules folder (default: rules/)"
        )
        if name == "approve":
            step.add_argument(
                "--name", default=None, metavar="RULE_ID", help="the id to give the written rule"
            )
            _verify_options(step)
    return parser


def _verify_options(step: argparse.ArgumentParser) -> None:
    step.add_argument("--traces", default=DEFAULT_TRACES_ARG, help="folder of trace files")
    step.add_argument("--properties", default=str(DEFAULT_PROPERTIES), help="the properties file")
    step.add_argument("--tools", default=str(DEFAULT_TOOLS), help="the tool model file")
    step.add_argument(
        "--depth",
        type=int,
        default=DEFAULT_DEPTH,
        help=f"calls to search, {MIN_DEPTH} to {MAX_DEPTH}",
    )
    step.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="seconds for the re-verification",
    )


def _fail(message: str) -> None:
    print(f"greenflag review: {clean_text(message)}", file=sys.stderr)


@dataclass(frozen=True, slots=True)
class _ApproveOptions:
    """Where approve looks and how hard it searches, checked once at the edge."""

    rules: Path
    traces: str
    properties: Path
    tools: Path
    depth: int
    timeout_s: float
    name: str | None = None


def _rules_folder(value: str) -> Path:
    """The --rules folder, or a ReviewError that points at `init` when it is missing."""
    rules = Path(value)
    if not rules.exists() and not rules.is_symlink():
        raise ReviewError(
            "rules not found. Run 'greenflag init refunds', 'coding' or 'oncall' here, "
            "or pass --rules PATH."
        )
    if not rules.is_dir():
        raise ReviewError(f"--rules must be a folder: {display_value(value)}")
    return rules


def _approve_options(parsed: argparse.Namespace) -> _ApproveOptions:
    depth: int = parsed.depth
    timeout_s: float = parsed.timeout
    if not MIN_DEPTH <= depth <= MAX_DEPTH:
        raise ReviewError(f"depth must be {MIN_DEPTH} to {MAX_DEPTH}, got {depth}")
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ReviewError(f"timeout must be a positive number of seconds, got {timeout_s}")
    rules = _rules_folder(parsed.rules)
    return _ApproveOptions(
        rules,
        parsed.traces,
        Path(parsed.properties),
        Path(parsed.tools),
        depth,
        timeout_s,
        parsed.name,
    )


def _review(parsed: argparse.Namespace, clock: Callable[[], str], login: Callable[[], str]) -> int:
    root = Path.cwd()
    if parsed.action is None:
        return _list(root, parsed.rules)
    options = _approve_options(parsed) if parsed.action == "approve" else None
    who = _who(parsed.by, login)
    proposal = _find(root, parsed.proposal_id)
    if options is not None:
        return _approve(root, options, proposal, who, clock)
    return _reject(root, proposal, who, clock)


def _who(by: str | None, login: Callable[[], str]) -> str:
    if by is None:
        try:
            by = login()
        except (OSError, KeyError, ImportError) as err:
            raise ReviewError("cannot tell who you are: pass --by NAME") from err
    if not by.strip() or len(by) > MAX_WHO_CHARS:
        raise ReviewError(f"--by must be 1 to {MAX_WHO_CHARS} characters")
    if any(is_unsafe_char(char) for char in by):
        raise ReviewError("--by must not hold control or bidirectional characters")
    return by


def _find(root: Path, proposal_id: str) -> Proposal:
    for proposal in read_proposals(root):
        if proposal.id == proposal_id:
            return proposal
    raise ReviewError(f"no proposal with id {display_value(proposal_id)}")


def _list(root: Path, rules_arg: str) -> int:
    proposals = read_proposals(root)
    if not proposals:
        print(NO_PROPOSALS)
        return OK_EXIT
    # Proposals exist, so the rules decide what is "applied": a missing folder is a wrong place.
    applied = _applied_ids(_rules_folder(rules_arg))
    decisions = read_decisions(root)
    shown = 0
    opened = False
    for proposal in proposals:
        state = decision_state(decisions, proposal.id)
        if state is None:
            opened = True
            print(clean_text(proposal.id))
            if proposal.sentence:
                print(f"  {clean_text(proposal.sentence)}")
            if note := precedence_note(proposal.pattern):
                print(f"  {note}")
        elif state == "approved" and _applied_id(decisions, proposal.id) not in applied:
            print(f"{clean_text(proposal.id)}  approved, not applied")
        else:
            continue
        shown += 1
    if not shown:
        print(NO_PROPOSALS)
    elif opened:
        print(APPROVE_HINT)
    return OK_EXIT


def _applied_id(decisions: list[Decision], proposal_id: str) -> str:
    made = next(found for found in decisions if found.id == proposal_id)
    return made.name or made.id


def _applied_ids(rules: Path) -> set[str]:
    """Rule ids in rules/learned.dw; an unreadable or missing file holds none."""
    path = rules / LEARNED_RULES_FILE
    try:
        return {rule.rule_id for rule in parse_rules(path.read_text(encoding="utf-8"), str(path))}
    except (OSError, ValueError):
        return set()


def _standing(root: Path, proposal_id: str) -> Decision | None:
    return next((made for made in read_decisions(root) if made.id == proposal_id), None)


def _reject(root: Path, proposal: Proposal, who: str, clock: Callable[[], str]) -> int:
    mine = new_decision(proposal, "rejected", who, clock=clock)
    standing, written = decide_once(root, mine)
    shown = clean_text(proposal.id)
    if standing.decision == "approved":
        raise ReviewError(f"{shown} was already approved, so it cannot be rejected")
    if not written:
        print(f"{shown} is already rejected")
        return OK_EXIT
    print(f"rejected {shown} (by {clean_text(who)})")
    return OK_EXIT


def _approve(
    root: Path,
    options: _ApproveOptions,
    proposal: Proposal,
    who: str,
    clock: Callable[[], str],
) -> int:
    standing = _standing(root, proposal.id)
    if standing is not None and options.name not in (None, standing.name or standing.id):
        raise ReviewError(
            f"{clean_text(proposal.id)} was already approved as "
            f"{clean_text(standing.name or standing.id)}, so it cannot be named "
            f"{display_value(options.name)}"
        )
    if standing is None:
        if options.name is not None:
            _require_unused_name(root, options.rules, proposal, options.name)
        verification = _reverify(root, options, proposal)
        mine = new_decision(
            proposal, "approved", who, verification=verification, clock=clock, name=options.name
        )
        # the first decision wins, even against a racing one
        name = options.name or proposal.id

        def guard() -> None:
            _require_unused_name(root, options.rules, proposal, name)

        standing, _written = decide_once(root, mine, guard)
    shown = clean_text(proposal.id)
    if standing.decision == "rejected":
        raise ReviewError(f"{shown} was already rejected, so it cannot be approved")
    if standing.proposal_sha256 != proposal_digest(proposal):
        raise ReviewError(
            f"{shown} changed after it was approved: not writing its rule. "
            f"Run greenflag learn {DEFAULT_TRACES_ARG}/ again"
        )
    rule_id = standing.name or standing.id
    rule = standing.rule if standing.name is None else renamed_rule(standing.rule, standing.name)
    try:
        add_learned_rule(options.rules, rule_id, rule)
    except AlreadyPresentError:
        print(f"{shown} is already approved")
        return OK_EXIT
    as_name = "" if standing.name is None else f" as {clean_text(standing.name)}"
    print(
        f"approved {shown}{as_name} (by {clean_text(standing.who)}): "
        f"rule added to {LEARNED_RULES_FILE}"
    )
    return OK_EXIT


def _require_unused_name(root: Path, rules: Path, proposal: Proposal, name: str) -> None:
    """Refuse a --name that is malformed or already taken.

    Taken means: the id of a loaded rule (learned.dw included), the id of another proposal, or an
    id or name in decisions.jsonl (an approved rule may not be in learned.dw yet).
    """
    renamed_rule(proposal.rule, name)
    taken = {rule_id_key(rule.rule_id) for _path, found in load_rule_files(rules) for rule in found}
    taken |= {rule_id_key(other.id) for other in read_proposals(root) if other.id != proposal.id}
    for made in read_decisions(root):
        if made.id != proposal.id:
            taken |= {rule_id_key(made.id), *([rule_id_key(made.name)] if made.name else [])}
    if rule_id_key(name) in taken:
        raise ReviewError(f"--name {display_value(name)} is already taken by another rule")


def _reverify(
    root: Path, options: _ApproveOptions, proposal: Proposal
) -> tuple[tuple[str, Verdict], ...]:
    """Refuse unless the proposal still verifies against today's rules, properties and traces."""
    if rules_digest(options.rules) != proposal.rules_sha256:
        raise StaleProposalError(STALE_PROPOSAL)
    inputs = load_verify_inputs(options.rules, options.properties, options.tools)
    events = [found for _name, found in read_sessions(options.traces)]
    incidents = incident_sessions(root)
    result = verify_rule(
        proposal.rule, inputs, events, incidents, depth=options.depth, timeout_s=options.timeout_s
    )
    if result.reason in RULES_CHANGED_REASONS:
        raise StaleProposalError(STALE_PROPOSAL)
    if not result.ok:
        raise ReviewError(
            f"cannot approve {clean_text(proposal.id)}: it no longer verifies "
            f"({result.reason}). Run greenflag learn {DEFAULT_TRACES_ARG}/ again"
        )
    return verdicts_from(result.properties)
