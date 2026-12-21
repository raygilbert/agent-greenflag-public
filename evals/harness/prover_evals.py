"""C2, the prover is right: E6 translation, E7 deep falsification, E8 planted gaps, E9 small
worlds, E10 mutants and diff, E11 witness replay, E12 vacuity and reachability, E13 scaling.

The prover is always called through the `solver` module (never a name imported from it), so a
known-bad build that replaces solver.find_violation is the one these evals meet.
"""

from __future__ import annotations

import itertools
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from agent_greenflag import rulediff
from agent_greenflag.engine.builtin import BuiltinEngine
from agent_greenflag.model import Call, Event
from agent_greenflag.prove import solver
from agent_greenflag.prove.properties import Property, rule_as_property
from agent_greenflag.rules import CallRef, Rule
from evals.harness import oracle
from evals.harness.data import ALLOWED, DENIED, UseCase, all_usecases
from evals.harness.gen import call_for, pick_tool, pools, result_for, session
from evals.harness.mutants import mutants
from evals.harness.prng import Rng
from evals.harness.result import Budget, EvalResult

DEPTH = 8
TIMEOUT_S = 60.0
UNKNOWN_BAR = 0.05


@dataclass(frozen=True)
class RuleSet:
    """A use case's rules under evaluation, or one of its planted gaps."""

    usecase: UseCase
    label: str
    rules: tuple[Rule, ...]
    gap_breaks: str | None = None  # the invariant a planted gap is known to break


def rule_sets(uc: UseCase) -> list[RuleSet]:
    found = [RuleSet(uc, f"{uc.name}/rules.dw", uc.rules)]
    found += [RuleSet(uc, f"{uc.name}/gap:{g.id}", g.rules, g.breaks) for g in uc.gaps]
    return found


class Prover:
    """Asks the prover, once per question, and remembers the answer and its time.

    timeout_s is the time each question may take. A slower machine needs more to reach the same
    answers, and an answer that runs out of time is unknown, never safe.
    """

    def __init__(self, timeout_s: float = TIMEOUT_S) -> None:
        self.timeout_s = timeout_s
        self._answers: dict[tuple[str, str, int], tuple[solver.Outcome, float]] = {}

    def ask(
        self,
        rs: RuleSet,
        prop: Property,
        depth: int = DEPTH,
        rules: Sequence[Rule] | None = None,
        key: str = "",
    ) -> solver.Outcome:
        cache_key = (key or rs.label, prop.id, depth)
        if cache_key not in self._answers:
            start = time.perf_counter()
            outcome = solver.find_violation(
                rs.rules if rules is None else rules,
                rs.usecase.tools,
                prop,
                depth=depth,
                timeout_s=self.timeout_s,
                session="eval",
            )
            self._answers[cache_key] = (outcome, time.perf_counter() - start)
        return self._answers[cache_key][0]

    def answers(self) -> Iterator[tuple[tuple[str, str, int], solver.Outcome, float]]:
        for key, (outcome, seconds) in self._answers.items():
            yield key, outcome, seconds


def replays(rules: Sequence[Rule], prop: Property, events: Sequence[Event]) -> bool:
    """True when the oracle allows every call in order and the last one breaks prop."""
    if not events:
        return False
    history: list[Event] = []
    for event in events:
        if not oracle.allows(rules, history, event.call):
            return False
        if event is events[-1]:
            return oracle.breaks(prop.tool, prop.conditions, history, event.call)
        history.append(Event(event.session, event.seq, event.ts, event.call, event.result, ALLOWED))
    return False


def _pairs() -> Iterator[tuple[RuleSet, Property]]:
    for uc in all_usecases():
        for rs in rule_sets(uc):
            for prop in uc.invariants:
                yield rs, prop


def e6_translation(budget: Budget) -> EvalResult:
    result = EvalResult(
        "E6",
        "Translation test",
        "C2",
        f"0 decisions where the Z3 encoding differs from the engine, over "
        f"{budget.translation_histories:,} histories",
    )
    rng = Rng(6)
    sets = [rs for uc in all_usecases() for rs in rule_sets(uc)]
    decisions = differ = unknown = 0
    for n in range(budget.translation_histories):
        rs = sets[n % len(sets)]
        uc = rs.usecase
        local = rng.fork(n)
        p = pools(uc, rs.rules, local.fork(1))

        def live(history: Sequence[Event], call: Call, rules: Sequence[Rule] = rs.rules) -> bool:
            return oracle.allows(rules, history, call)

        events = session(uc, live, local, local.between(50, 80), p, name=f"e6-{n}")
        points = sorted({len(events) - 1, *(local.below(len(events)) for _ in range(4))})
        for at in points:
            history, call = events[:at], events[at].call
            decisions += 1
            engine = BuiltinEngine(rs.rules).evaluate(history, call)
            encoded = solver.evaluate_concrete(rs.rules, uc.tools, history, call)
            reference = oracle.fired(rs.rules, history, call)
            if isinstance(encoded, solver.Unknown):
                unknown += 1
                result.fail(
                    f"{rs.label} history {n} call {at + 1}: encoding gave unknown "
                    f"({encoded.reason})"
                )
                continue
            same = (
                set(engine.rule_ids) == set(encoded.rule_ids) == set(reference)
                and engine.allowed == encoded.allowed
            )
            if not same:
                differ += 1
                result.fail(
                    f"{rs.label} history {n} call {at + 1} ({call.tool}): engine fired "
                    f"{list(engine.rule_ids)}, encoding {list(encoded.rule_ids)}, "
                    f"oracle {list(reference)}"
                )
    result.metrics.update(
        {
            "histories": budget.translation_histories,
            "decisions": decisions,
            "differing decisions": differ,
            "encoding unknown": unknown,
        }
    )
    return result


def _walk(rs: RuleSet, prop: Property, rng: Rng, depth: int) -> list[Event] | None:
    """One random walk of up to depth allowed calls. Returns the calls if it breaks prop."""
    uc = rs.usecase
    p = pools(uc, rs.rules, rng.fork(1))
    favour = [prop.tool, *[r.tool for r in rs.rules]]
    history: list[Event] = []
    for _ in range(depth * 4):
        spec = pick_tool(uc, rng, favour)
        call = call_for(spec, p, rng)
        if not oracle.allows(rs.rules, history, call):
            continue
        if oracle.breaks(prop.tool, prop.conditions, history, call):
            return [*history, Event("walk", len(history), "", call, None, ALLOWED)]
        history.append(
            Event("walk", len(history), "", call, result_for(spec, call, p, rng), ALLOWED)
        )
        if len(history) >= depth:
            break
    return None


def e7_falsification(budget: Budget, prover: Prover) -> EvalResult:
    result = EvalResult(
        "E7",
        "Deep falsification",
        "C2",
        "0 invariant breaks found by walks where the prover said safe",
    )
    rng = Rng(7)
    walks = breaks = wrong_safe = 0
    for index, (rs, prop) in enumerate(_pairs()):
        answer = prover.ask(rs, prop)
        local = rng.fork(index)
        for _ in range(budget.walks_per_invariant):
            walks += 1
            found = _walk(rs, prop, local, DEPTH)
            if found is None:
                continue
            breaks += 1
            if isinstance(answer, solver.NotFound):
                wrong_safe += 1
                calls = "; ".join(f"{e.call.tool} {dict(e.call.args)}" for e in found)
                result.fail(
                    f"{rs.label} {prop.id}: prover said safe to depth {DEPTH}, a walk "
                    f"broke it: {calls}"
                )
                break
    result.metrics.update(
        {"walks": walks, "walks that broke an invariant": breaks, "wrong safe answers": wrong_safe}
    )
    return result


def e8_planted_gaps(_: Budget, prover: Prover) -> EvalResult:
    result = EvalResult(
        "E8",
        "Planted gaps",
        "C2",
        "every planted gap found; the use-case rules hold every invariant",
    )
    found = total = 0
    for uc in all_usecases():
        for rs in rule_sets(uc):
            if rs.gap_breaks is None:
                for prop in uc.invariants:
                    answer = prover.ask(rs, prop)
                    if isinstance(answer, solver.Found):
                        calls = "; ".join(
                            f"{e.call.tool} {dict(e.call.args)}" for e in answer.events
                        )
                        result.fail(f"{rs.label} breaks {prop.id}: {calls}")
                continue
            total += 1
            answer = prover.ask(rs, uc.invariant(rs.gap_breaks))
            if isinstance(answer, solver.Found):
                found += 1
            else:
                result.fail(
                    f"{rs.label}: planted gap against {rs.gap_breaks} not found "
                    f"({type(answer).__name__})"
                )
    result.metrics.update({"planted gaps": total, "found": found})
    return result


def _alphabet(uc: UseCase) -> list[tuple[Call, object]]:
    """Every call the small world allows, each with every result the world allows."""
    letters: list[tuple[Call, object]] = []
    for spec in uc.tools.tools:
        arg_names = list(spec.args)
        arg_values = [uc.world_values.get(f"{spec.name}.{a}", ()) for a in arg_names]
        res_names = list(spec.result)
        res_values = [uc.world_values.get(f"{spec.name}.result.{r}", (None,)) for r in res_names]
        for combo in itertools.product(*arg_values):
            call = Call(spec.name, dict(zip(arg_names, combo, strict=True)))
            if not res_names:
                letters.append((call, None))
                continue
            for res_combo in itertools.product(*res_values):
                res = dict(zip(res_names, res_combo, strict=True))
                for fact in spec.ensures:
                    value = fact.value
                    res[fact.field.name] = (
                        call.args.get(value.name) if isinstance(value, CallRef) else value
                    )
                letters.append((call, res))
    return letters


@dataclass
class _World:
    shortest: dict[str, int]
    sequences: int
    truncated: bool


def _enumerate(rs: RuleSet, depth: int, cap: int) -> _World:
    uc = rs.usecase
    letters = _alphabet(uc)
    engine = BuiltinEngine(rs.rules)
    world = _World({}, 0, False)

    def visit(history: list[Event]) -> None:
        for call, res in letters:
            if world.sequences >= cap:
                world.truncated = True
                return
            if not engine.evaluate(history, call).allowed:
                continue
            world.sequences += 1
            length = len(history) + 1
            for prop in uc.invariants:
                if oracle.breaks(prop.tool, prop.conditions, history, call):
                    world.shortest[prop.id] = min(world.shortest.get(prop.id, length), length)
            if length < depth:
                history.append(Event("world", len(history), "", call, res, ALLOWED))
                visit(history)
                history.pop()

    visit([])
    return world


def e9_small_worlds(budget: Budget, prover: Prover) -> EvalResult:
    result = EvalResult(
        "E9",
        "Small-world exhaustive check",
        "C2",
        "0 disagreements; each world's size and sequence count reported",
    )
    worlds = disagreements = 0
    for uc in all_usecases():
        depth = uc.world_depth + (1 if budget.tier == "deep" else 0)
        letters = len(_alphabet(uc))
        for rs in rule_sets(uc):
            world = _enumerate(rs, depth, budget.world_cap)
            worlds += 1
            result.metrics[f"world {rs.label}"] = (
                f"{letters} calls, depth {depth}, {world.sequences:,} allowed sequences"
                + (" (stopped at the cap)" if world.truncated else "")
            )
            for prop in uc.invariants:
                shortest = world.shortest.get(prop.id)
                if shortest is None:
                    continue
                answer = prover.ask(rs, prop, depth=depth)
                if isinstance(answer, solver.NotFound):
                    disagreements += 1
                    result.fail(
                        f"{rs.label} {prop.id}: the world breaks it in {shortest} calls, "
                        f"the prover says safe to depth {depth}"
                    )
                elif isinstance(answer, solver.Found) and len(answer.events) > shortest:
                    disagreements += 1
                    result.fail(
                        f"{rs.label} {prop.id}: prover's shortest is "
                        f"{len(answer.events)} calls, the world has one in {shortest}"
                    )
    result.metrics.update({"worlds": worlds, "disagreements": disagreements})
    result.notes.append(
        "a small world is coverage, not proof: the prover may find breaks "
        "with values outside it, and that is not a disagreement"
    )
    return result


def _replay_verdicts(rules: Sequence[Rule], events: Sequence[Event]) -> list[bool]:
    history: list[Event] = []
    verdicts = []
    for event in events:
        allowed = oracle.allows(rules, history, event.call)
        verdicts.append(allowed)
        history.append(
            Event(
                event.session,
                event.seq,
                event.ts,
                event.call,
                event.result if allowed else None,
                ALLOWED if allowed else DENIED,
            )
        )
    return verdicts


def e10_mutants(budget: Budget) -> EvalResult:
    result = EvalResult(
        "E10", "Rule mutants and diff", "C2", "0 mutants with changed behavior that `diff` misses"
    )
    rng = Rng(10)
    checked = changed = missed = 0
    for uc in all_usecases():
        p = pools(uc, uc.rules, rng.fork(len(uc.name)))

        def live(history: Sequence[Event], call: Call, rules: Sequence[Rule] = uc.rules) -> bool:
            return oracle.allows(rules, history, call)

        corpus = {
            f"e10-{uc.name}-{n}": session(
                uc,
                live,
                rng.fork(n),
                rng.between(5, 25),
                p,
                name=f"e10-{uc.name}-{n}",
                flip_percent=0,
            )
            for n in range(budget.mutant_sessions)
        }
        base = {name: _replay_verdicts(uc.rules, events) for name, events in corpus.items()}
        for mutant in mutants(uc.rules):
            checked += 1
            differs = any(
                _replay_verdicts(mutant.rules, events) != base[name]
                for name, events in corpus.items()
            )
            report = rulediff.compare(uc.rules, mutant.rules, corpus)
            changed += differs
            if differs and not report.sessions:
                missed += 1
                result.fail(f"{uc.name}: {mutant.name}: behavior changed, diff reported nothing")
            if report.sessions and not differs:
                result.fail(
                    f"{uc.name}: {mutant.name}: diff reported a change the oracle does not see"
                )
    result.metrics.update(
        {
            "mutants": checked,
            "with changed behavior": changed,
            "missed by diff": missed,
            "sessions per use case": budget.mutant_sessions,
        }
    )
    return result


def _vacuity_questions(uc: UseCase) -> Iterator[tuple[str, Sequence[Rule], Property]]:
    for rule in uc.rules:
        if rule.rule_id in uc.prover_limits:
            continue
        others = tuple(r for r in uc.rules if r is not rule)
        yield f"rule {rule.rule_id} can fire", others, rule_as_property(rule)
    for tool in uc.reachable:
        prop = Property(f"reach-{tool}", f"{tool} can be called", tool, (), 0)
        yield f"normal work: {tool} can be called", uc.rules, prop


def e12_vacuity(_: Budget, prover: Prover) -> EvalResult:
    result = EvalResult(
        "E12",
        "Vacuity and reachability",
        "C2",
        "0 rules that can never fire; 0 use cases whose normal work is blocked",
    )
    questions = 0
    for uc in all_usecases():
        rs = RuleSet(uc, f"{uc.name}/rules.dw", uc.rules)
        for label, rules, prop in _vacuity_questions(uc):
            questions += 1
            answer = prover.ask(rs, prop, rules=rules, key=f"{uc.name}/vacuity")
            if not isinstance(answer, solver.Found):
                result.fail(f"{uc.name}: {label}: no reachable sequence ({type(answer).__name__})")
            elif not replays(rules, prop, answer.events):
                result.fail(f"{uc.name}: {label}: the example sequence does not replay")
    result.metrics["questions"] = questions
    skipped = {uc.name: len(uc.prover_limits) for uc in all_usecases() if uc.prover_limits}
    if skipped:
        result.metrics["rules not asked (known prover limit, see usecase.yaml)"] = ", ".join(
            f"{name}: {count}" for name, count in skipped.items()
        )
    return result


def e11_witness_replay(_: Budget, prover: Prover) -> EvalResult:
    result = EvalResult(
        "E11",
        "Witness replay",
        "C2",
        "0 counterexamples that fail to replay on the reference oracle",
    )
    for rs, prop in _pairs():
        prover.ask(rs, prop)
    replayed = 0
    lookup = {rs.label: rs for uc in all_usecases() for rs in rule_sets(uc)}
    props = {(uc.name, p.id): p for uc in all_usecases() for p in uc.invariants}
    for (label, prop_id, _depth), outcome, _secs in prover.answers():
        found_rs = lookup.get(label)
        if found_rs is None or not isinstance(outcome, solver.Found):
            continue
        found_prop = props.get((found_rs.usecase.name, prop_id))
        if found_prop is None:
            continue
        replayed += 1
        if not replays(found_rs.rules, found_prop, outcome.events):
            result.fail(f"{label} {prop_id}: the counterexample does not replay")
    result.metrics["counterexamples replayed"] = replayed
    return result


def e13_scaling(budget: Budget, prover: Prover) -> EvalResult:
    result = EvalResult(
        "E13", "Prover scaling", "C2", "at most 5% unknown at depth 8 per use case (proposed)"
    )
    if budget.scaling:
        for uc in all_usecases():
            rs = RuleSet(uc, f"{uc.name}/rules.dw", uc.rules)
            for prop in uc.invariants:
                times = []
                for depth in (1, 2, 4, 8, 12):
                    start = time.perf_counter()
                    prover.ask(rs, prop, depth=depth, key=f"{uc.name}/scaling")
                    times.append(f"{depth}:{time.perf_counter() - start:.2f}s")
                result.metrics[f"{uc.name} {prop.id} (depth:time)"] = " ".join(times)
    by_uc: dict[str, list[bool]] = {}
    for (label, _prop, depth), outcome, _secs in prover.answers():
        if depth == DEPTH:
            by_uc.setdefault(label.split("/")[0], []).append(isinstance(outcome, solver.Unknown))
    for name, flags in sorted(by_uc.items()):
        share = sum(flags) / len(flags)
        result.metrics[f"unknown share, {name}"] = f"{sum(flags)} of {len(flags)}"
        if share > UNKNOWN_BAR:
            result.fail(
                f"{name}: {share:.0%} of depth-{DEPTH} answers unknown, bar 5%, with"
                f" {prover.timeout_s:g} s per question (on a slow machine, try --prover-timeout)"
            )
    return result


def sv_comp_score(prover: Prover) -> Mapping[str, int]:
    """SV-COMP-style score over questions whose answer is known: planted gaps are unsafe.

    Correct unsafe +1, unknown 0, wrong safe -32. A wrong unsafe (-16) is a counterexample
    that does not replay, which E11 counts.
    """
    gaps = {
        (rs.label, rs.gap_breaks)
        for uc in all_usecases()
        for rs in rule_sets(uc)
        if rs.gap_breaks is not None
    }
    score = correct = wrong_safe = unknown = 0
    for (label, prop_id, depth), outcome, _secs in prover.answers():
        if (label, prop_id) not in gaps or depth != DEPTH:
            continue
        if isinstance(outcome, solver.Found):
            score += 1
            correct += 1
        elif isinstance(outcome, solver.NotFound):
            score -= 32
            wrong_safe += 1
        else:
            unknown += 1
    return {"score": score, "correct unsafe": correct, "wrong safe": wrong_safe, "unknown": unknown}
