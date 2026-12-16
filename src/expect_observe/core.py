"""The pure decision core shared by the sync and async machines."""

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from expect_observe import diagrams
from expect_observe.errors import Anomaly, MachineAlreadyRan, ResumeNotAllowed
from expect_observe.runtime import Runtime
from expect_observe.state import (
    WILDCARD,
    _StateDefinition,
    crosses_priority,
    transition_allows,
)
from expect_observe.store import _Store
from expect_observe.types import (
    Cycle,
    Detection,
    Done,
    Evidence,
    Expect,
    Finished,
    MachineSnapshot,
    Mode,
    NearMiss,
    ObservedEntry,
    ObservedEvidence,
    Outcome,
    Paused,
    RunResult,
    StateName,
    StateSnapshot,
    Stay,
    TransitionSnapshot,
    UnknownState,
)
from expect_observe.validation import (
    stop_requested,
    validate_machine_args,
    validate_run_args,
    validate_states,
)


@dataclass
class _RunState:
    """Mutable bookkeeping for one stretch of cycles.

    The loops own no decision state of their own: they collect
    evidence, act, and sleep, while the core reads and writes this.
    """

    last: StateName | None = None
    previous: StateName | None = None
    expected: tuple[StateName, ...] | None = None
    expected_from: StateName | None = None
    cycle_expected: tuple[StateName, ...] = ()
    entered_at: float | None = None
    deadline: float | None = None
    acts: dict[StateName, int] = field(default_factory=dict)
    cycles: int = 0
    entered: bool = False
    unknown_cycles: int = 0
    unknown_episode: UnknownState | None = None


@dataclass
class _CycleRecord:
    """Mutable bookkeeping for one cycle, only when reporting it.

    A loop creates one per cycle only when the caller passed
    ``on_cycle``; without a callback nothing is timed, copied, or
    built. The loop fills it as the cycle unfolds and hands the
    frozen :class:`Cycle` to the callback exactly once, on every
    way out of the cycle: normal, unknown, aborted reobservation,
    final, paused, and anomaly alike.
    """

    cycle: int
    expected: tuple[StateName, ...] | None
    observed: StateName | None = None
    candidates: tuple[StateName, ...] = ()
    evidence: ObservedEvidence = field(default_factory=dict)
    outcome: str | None = None
    detect_ms: dict[StateName, float] = field(default_factory=dict)
    detector_errors: dict[StateName, str] = field(default_factory=dict)
    act_ms: float | None = None
    emitted: bool = False

    def build(self, machine: str) -> Cycle:
        """Freeze the record, copying every mutable field."""
        return Cycle(
            machine=machine,
            cycle=self.cycle,
            observed=self.observed,
            candidates=self.candidates,
            evidence={name: dict(checks) for name, checks in self.evidence.items()},
            expected=self.expected,
            outcome=self.outcome,
            detect_ms=dict(self.detect_ms),
            detector_errors=dict(self.detector_errors),
            act_ms=self.act_ms,
        )


@dataclass
class _ObservationDecision:
    """What one observation decided, anomaly still unraised.

    The loops report the observation before anything else the
    turn does, so an anomaly the observation earned travels in
    here instead of raising past the report: ``candidates`` are
    the states still tied after tie-breaking, empty for unknown,
    one for confirmed, several for ambiguous, ``current`` is the
    confirmed state when there is one, ``unknown`` is the grace
    declaration of an unknown turn still riding through, and
    ``anomaly`` is raised by the loop after reporting.
    """

    candidates: tuple[StateName, ...]
    current: StateName | None = None
    unknown: UnknownState | None = None
    anomaly: Anomaly | None = None


class _Core:
    """Pure decision core shared by the sync and async machines.

    The core never touches the world, never sleeps, and never calls
    a detector, an action, or a callback. A loop collects evidence
    and hands it over; the core returns decisions: the observed
    state, whether the job finished or paused, and the anomalies
    that bound a job, plus the run-once and resume guards.
    Validation, persistence, and diagrams live in their own modules
    and are composed here. What
    stays in each loop is only what differs: collecting evidence,
    calling ``act()``, invoking ``on_handoff``, and sleeping.
    """

    def __init__(
        self,
        name: str,
        states: Iterable[_StateDefinition],
        state_type: type[_StateDefinition],
        state_kind: str,
        mode: Mode = "lenient",
        store: str | Path | None = None,
        max_acts_per_state: int | None = 20,
        perpetual: bool = False,
        unknown_grace_cycles: int = 3,
        reobserve_before_act: bool = True,
        near_miss_max_missing: int = 1,
    ) -> None:
        """Create the core, validating the definition as machines do."""
        validate_machine_args(
            name,
            mode,
            max_acts_per_state,
            unknown_grace_cycles,
            reobserve_before_act,
            near_miss_max_missing,
        )
        self.name = name
        self.mode = mode
        self.store = store
        self.max_acts_per_state = max_acts_per_state
        self.perpetual = perpetual
        self.unknown_grace_cycles = unknown_grace_cycles
        self.reobserve_before_act = reobserve_before_act
        self.near_miss_max_missing = near_miss_max_missing
        self._state_type = state_type
        self._state_kind = state_kind
        self.states = validate_states(
            list(states), state_type, state_kind, perpetual, name
        )
        self.evidence: ObservedEvidence = {}
        self._store = _Store(store)
        self._unknown_episodes: list[UnknownState] = []
        self._expected_edges: set[tuple[StateName, StateName]] = set()
        self._ran = False
        self._paused_handoff: StateName | None = None
        self._resume_blocked_reason = "it has not run yet"

    def validate(self) -> None:
        """Check the state definitions again, as construction did."""
        validate_states(
            list(self.states.values()),
            self._state_type,
            self._state_kind,
            self.perpetual,
            self.name,
        )

    def snapshot(self) -> MachineSnapshot:
        """Declared shape as frozen serializable data, no instances.

        Validated first, as construction was, so a definition
        mutated into incoherence raises instead of exporting a
        portrait no run could follow.
        """
        self.validate()
        return MachineSnapshot(
            machine=self.name,
            mode=self.mode,
            perpetual=self.perpetual,
            near_miss_max_missing=self.near_miss_max_missing,
            states=tuple(
                StateSnapshot(
                    name=state.name,
                    label=state.label,
                    checks=tuple(state.checks),
                    priority=state.priority,
                    final=bool(state.final),
                    handoff=bool(state.handoff),
                )
                for state in self.states.values()
            ),
            transitions=tuple(
                TransitionSnapshot(source=state.name, target=target, label=label)
                for state in self.states.values()
                for target, label in state.transitions.items()
            ),
        )

    def begin_run(self, poll: float, max_cycles: int | None) -> _RunState:
        """Spend the job and return fresh cycle bookkeeping."""
        if self._ran:
            hint = (
                "it is paused at a handoff: continue it with resume()"
                if self._paused_handoff is not None
                else "build a fresh machine for another job, for example "
                "by calling your builder function again"
            )
            raise MachineAlreadyRan(f"machine {self.name!r} has already run: {hint}")
        validate_run_args(poll, max_cycles)
        self.validate()
        self._ran = True
        return _RunState()

    def begin_resume(self, poll: float, max_cycles: int | None) -> _RunState:
        """Continue a handoff pause with fresh budget and clock."""
        if self._paused_handoff is None:
            raise ResumeNotAllowed(
                f"machine {self.name!r} cannot resume: "
                f"{self._resume_blocked_reason}. Only a job paused at "
                "a handoff state resumes; build a fresh machine "
                "through the builder for another job"
            )
        validate_run_args(poll, max_cycles)
        self.validate()
        paused = self._paused_handoff
        self._paused_handoff = None
        return _RunState(last=paused)

    def candidates_from_evidence(
        self, collected: Mapping[StateName, Detection | None]
    ) -> list[StateName]:
        """Turn collected detector results into matching state names.

        A ``None`` entry marks a detector that raised: it does not
        match. Named evidence is kept in :attr:`evidence`.
        """
        found = []
        self.evidence = {}
        for name in self.states:
            if self.record_detection(name, collected.get(name)):
                found.append(name)
        return found

    def record_detection(self, name: StateName, result: Detection | None) -> bool:
        """Record one detector result as evidence; report the match.

        A ``None`` result marks a detector that raised: it does not
        match and leaves no evidence behind.
        """
        if result is None:
            self.evidence.pop(name, None)
            return False
        evidence: Evidence = (
            dict(result) if isinstance(result, Mapping) else {name: bool(result)}
        )
        self.evidence[name] = evidence
        return bool(evidence) and all(evidence.values())

    def near_misses(self) -> tuple[NearMiss, ...]:
        """Summarize states that almost matched the last evidence.

        A state qualifies when at least one named check held and
        between one and ``near_miss_max_missing`` checks failed.
        Zero held is no relation to the observed reality, and a
        plain boolean detector, normalized to one check, never
        qualifies. Fewest missing first, declaration order
        breaking ties, so the closest state reads first.
        """
        if self.near_miss_max_missing == 0:
            return ()
        found = []
        for name, checks in self.evidence.items():
            missing = tuple(label for label, held in checks.items() if not held)
            if 1 <= len(missing) <= self.near_miss_max_missing and any(checks.values()):
                found.append(NearMiss(state=name, missing=missing))
        found.sort(key=lambda near: len(near.missing))
        return tuple(found)

    def reobserve_enabled(self, current: StateName) -> bool:
        """Report whether ``current`` reobserves before acting.

        The state's own setting wins; ``None`` inherits the
        machine-wide flag, which defaults to on.
        """
        setting = self.states[current].reobserve_before_act
        return self.reobserve_before_act if setting is None else setting

    def _surviving_candidates(
        self,
        cands: list[StateName],
        last: StateName | None,
        expected: StateName | Iterable[StateName] | None,
    ) -> list[StateName]:
        """Break the tie as far as priority and history can.

        Exactly one candidate confirms itself. With several,
        priority breaks the tie first: only candidates sharing the
        highest priority stay in the tie, whatever the values are,
        before history and expectation are consulted. History then
        keeps candidates reachable from ``last`` by a declared or
        observed transition, or equal to ``last``; a single
        expected destination among them wins, and a single
        survivor becomes the observed state. Several expected
        destinations matching at once stay ambiguous: the evidence
        itself does not say which branch the world took. What
        returns is who is still tied: empty, one, or several.
        """
        if len(cands) <= 1:
            return list(cands)
        top = max(self.states[c].priority for c in cands)
        tied = [c for c in cands if self.states[c].priority == top]
        if len(tied) == 1:
            return tied
        reachable: set[StateName] = set()
        if last in self.states:
            transitions = self.states[last].transitions
            if WILDCARD in transitions:
                # Generic permission reaches every valid state, so
                # no candidate is narrowed away for lacking a named
                # edge. Expectation still breaks the tie.
                reachable |= set(self.states)
            else:
                reachable |= set(transitions)
            reachable |= {t for (f, t) in self._store.observed if f == last}
            reachable.add(last)
        narrowed = [c for c in tied if c in reachable]
        expected_set = _expected_set(expected)
        favored = [c for c in narrowed if c in expected_set]
        if len(favored) == 1:
            return favored
        if len(narrowed) == 1:
            return narrowed
        if len(favored) > 1:
            return favored
        return narrowed or tied

    def decide(
        self,
        cands: list[StateName],
        last: StateName | None,
        expected: StateName | Iterable[StateName] | None,
    ) -> StateName:
        """Decide the observed state from candidates and history.

        The surviving candidates of :meth:`_surviving_candidates`
        read as the decision: none is an ``unknown`` anomaly, one
        is the observed state, and several still tied is an
        ``ambiguous`` anomaly naming who tied.
        """
        surviving = self._surviving_candidates(cands, last, expected)
        if not surviving:
            raise Anomaly(
                "unknown", "no detect() matched", near_misses=self.near_misses()
            )
        if len(surviving) > 1:
            raise Anomaly(
                "ambiguous",
                f"candidates={surviving} last={last}",
                near_misses=self.near_misses(),
            )
        return surviving[0]

    def observation(
        self, run: _RunState, cands: list[StateName]
    ) -> _ObservationDecision:
        """Decide one cycle's observation, with unknown grace.

        A valid candidate closes any unknown episode and is decided
        normally. No candidate consumes one grace cycle and returns
        the :class:`UnknownState` declaration for the loop to report
        once per episode; past the grace budget the turn earns the
        ``unknown`` anomaly. Zero grace earns it on the first
        unknown cycle. An ambiguous tie and a strict ``undeclared``
        landing earn their anomalies the same way. Nothing raises
        here: the loop reports the observation first, confirmed,
        unknown, or ambiguous, and raises what it earned after.
        """
        if cands:
            if run.unknown_episode is not None:
                self._close_unknown_episode(run)
            surviving = tuple(self._surviving_candidates(cands, run.last, run.expected))
            if len(surviving) > 1:
                return _ObservationDecision(
                    candidates=surviving,
                    anomaly=Anomaly(
                        "ambiguous",
                        f"candidates={list(surviving)} last={run.last}",
                        near_misses=self.near_misses(),
                    ),
                )
            current = surviving[0]
            try:
                self._validate_observed(run, current)
            except Anomaly as anomaly:
                return _ObservationDecision(
                    candidates=surviving, current=current, anomaly=anomaly
                )
            return _ObservationDecision(candidates=surviving, current=current)
        run.unknown_cycles += 1
        unknown = UnknownState(
            previous=run.last,
            expected=run.expected,
            cycles=run.unknown_cycles,
            grace_cycles=self.unknown_grace_cycles,
            evidence={k: dict(v) for k, v in self.evidence.items()},
            message=self._unknown_message(run),
        )
        run.unknown_episode = unknown
        if run.unknown_cycles > self.unknown_grace_cycles:
            self._close_unknown_episode(run)
            return _ObservationDecision(
                candidates=(),
                unknown=unknown,
                anomaly=Anomaly(
                    "unknown", unknown.message, near_misses=self.near_misses()
                ),
            )
        return _ObservationDecision(candidates=(), unknown=unknown)

    def _validate_observed(self, run: _RunState, current: StateName) -> None:
        """Apply the strict contract to an observed destination.

        After ``Expect`` or ``Stay``, landing outside both the
        expected set and the origin state's declared transitions is
        ``undeclared``. A wildcard transition declares generic
        permission, so any valid destination it covers is accepted.
        Crossing priority dispenses with the declared edge: a
        higher-priority state can interrupt any lower-priority
        state and return to any of them, while equal priority
        keeps the contract. Staying put and declared branches
        are accepted even when the expectation is not confirmed.
        After ``None`` there is no expectation, so any destination
        is accepted. Lenient mode records dynamic transitions and
        follows reality, so it never raises here.
        """
        if self.mode != "strict" or run.expected is None:
            return
        origin = run.expected_from
        if origin is None or current == origin:
            return
        if current in run.expected:
            return
        if transition_allows(self.states[origin], current):
            return
        if crosses_priority(self.states, origin, current):
            return
        raise Anomaly(
            "undeclared",
            f"{origin} -> {current} is neither expected {run.expected} nor declared",
        )

    def _unknown_message(self, run: _RunState) -> str:
        """Generic unknown explanation, evidence last, no domain words."""
        return (
            "No state matched the observed evidence "
            f"(previous={run.last!r}, expected={run.expected!r}, "
            f"unknown cycle {run.unknown_cycles} of "
            f"{self.unknown_grace_cycles} grace cycles). This is "
            "often a transient moment between modeled states that no "
            "state describes yet. Model the transient state, or "
            "raise unknown_grace_cycles if the gap is expected to "
            f"last longer. Evidence: {self.evidence}"
        )

    def _close_unknown_episode(self, run: _RunState) -> None:
        """Summarize and persist a finished unknown episode."""
        episode = run.unknown_episode
        if episode is None:
            return
        self._unknown_episodes.append(episode)
        self._store.unknown_episodes.append(
            {
                "previous": episode.previous,
                "expected": episode.expected,
                "cycles": episode.cycles,
                "grace_cycles": episode.grace_cycles,
                "last_seen": time.time(),
            }
        )
        self._store.save()
        run.unknown_episode = None
        run.unknown_cycles = 0
        # The world left the previous state for an unmodeled moment,
        # so re-entering any state starts its clock and budget fresh.
        run.entered = False
        run.entered_at = None
        run.deadline = None
        run.acts = {}

    def runtime_snapshot(
        self,
        run: _RunState,
        state: StateName,
        expected: tuple[StateName, ...] | None = None,
    ) -> Runtime:
        """Portrait of this cycle for ``state`` to read, never write.

        In ``detect()`` the state is a candidate: one different from
        the last observed state reads zero stay counters and that
        state as ``previous``, the one it would interrupt, while
        the state already being stayed in reads its real counters.
        In ``act()`` the state is the observed one, entered at the
        recorded transition, with the expectation that was active
        entering the cycle.
        """
        in_state = run.entered and run.last == state
        if in_state:
            previous = run.previous
            acts = run.acts.get(state, 0)
            seconds = (
                max(0.0, time.time() - run.entered_at)
                if run.entered_at is not None
                else 0.0
            )
        else:
            previous = run.last if run.last != state else run.previous
            acts = 0
            seconds = 0.0
        return Runtime(
            state=state,
            previous=previous,
            expected=run.expected or () if expected is None else expected,
            cycle=run.cycles,
            acts_in_state=acts,
            seconds_in_state=seconds,
        )

    def observe_decision(self, run: _RunState, current: StateName) -> None:
        """Record entering ``current``: transition, clock, budget."""
        run.cycle_expected = run.expected or ()
        run.expected = None
        run.expected_from = None
        if current == run.last and run.entered:
            return
        if run.last is not None and current != run.last:
            self._store.record(run.last, current, self.states)
            run.previous = run.last
        run.last = current
        run.entered = True
        run.entered_at = time.time()
        timeout = self.states[current].timeout
        run.deadline = None if timeout is None else run.entered_at + timeout
        # The budget bounds one continuous stay in a state, so an
        # observed transition, and a resume, start a fresh count. A
        # perpetual machine cycling between states is bounded per
        # visit, never by its total history, and a handoff pause
        # never eats budget.
        run.acts[current] = 0

    def pre_act(
        self,
        run: _RunState,
        current: StateName,
        ctx: Any,
        should_stop: Callable[[], bool] | None,
    ) -> Finished | None:
        """Decide stop and final before reobservation and ``act()``.

        Timeout and act budget wait in :meth:`act_guard`, after the
        reobservation: an aborted action consumes no budget, and a
        state the world already left does not time out.
        """
        if stop_requested(ctx, should_stop):
            return self.finish(current, "the job was stopped")
        if self.states[current].final:
            return self.finish(current, f"the job ended at final state {current!r}")
        return None

    def act_guard(self, run: _RunState, current: StateName) -> None:
        """Enforce timeout and consume one act from the budget."""
        if run.deadline is not None and time.time() > run.deadline:
            raise Anomaly("timeout", f"stuck in {current}")
        run.acts[current] = run.acts.get(current, 0) + 1
        if (
            self.max_acts_per_state is not None
            and run.acts[current] > self.max_acts_per_state
        ):
            raise Anomaly(
                "act_budget",
                f"{current}: more than {self.max_acts_per_state} "
                "actions without an observed transition",
            )

    def act_decision(
        self, run: _RunState, current: StateName, result: Outcome
    ) -> RunResult | None:
        """Decide what an ``act()`` outcome means for the job.

        Returning ``None`` from this method means keep cycling. A
        :class:`Paused` is a declared handoff pause the loop may
        still resolve through its callback before recording it with
        :meth:`pause`. An ``act()`` outcome of ``None`` means nothing
        is expected. ``Stay`` is exact sugar for expecting the
        current state.
        """
        state = self.states[current]
        if result is None:
            run.expected = None
            run.expected_from = None
            return None
        if isinstance(result, Done):
            if state.handoff:
                return Paused(
                    state=current,
                    need=state.need,
                    unknown_episodes=tuple(self._unknown_episodes),
                )
            return self.finish(
                current,
                f"the job ended with Done in state {current!r}, "
                "which is not a handoff state",
            )
        if isinstance(result, Stay):
            result = Expect(current)
        if isinstance(result, Expect):
            if self.mode == "strict":
                for target in result.targets:
                    if target not in self.states:
                        # The wildcard permits any valid destination,
                        # never an invented name.
                        raise Anomaly(
                            "undeclared",
                            f"{current} -> {target} is not a state in this machine",
                        )
                    if (
                        target != current
                        and not transition_allows(state, target)
                        and not crosses_priority(self.states, current, target)
                    ):
                        raise Anomaly(
                            "undeclared",
                            f"{current} -> {target} is not declared",
                        )
            run.expected = result.targets
            run.expected_from = current
            # Only the self-edge needs recording: declared branch
            # destinations already draw from ``transitions``, and an
            # undeclared expected destination stays dynamic when
            # observed in lenient mode.
            if current in result.targets:
                self._expected_edges.add((current, current))
            return None
        raise TypeError(
            f"act() in state {current!r} returned {result!r}: "
            "expected Expect, Stay, Done, or None"
        )

    def pause(self, paused: Paused) -> Paused:
        """Record an unresolved handoff pause for a later resume."""
        self._paused_handoff = paused.state
        self._resume_blocked_reason = "the job is paused"
        return paused

    def handoff_resolved(self, run: _RunState) -> None:
        """Reset budget and clock after an inline handoff resolution."""
        run.entered = False
        run.entered_at = None
        run.expected = None
        run.expected_from = None
        run.cycle_expected = ()
        run.deadline = None
        run.acts = {}

    def finish(self, current: StateName, reason: str) -> Finished:
        """End the job in ``current``, recording why resume is refused."""
        self._paused_handoff = None
        self._resume_blocked_reason = reason
        return Finished(state=current, unknown_episodes=tuple(self._unknown_episodes))

    def fail(self, exc: BaseException) -> None:
        """Record a terminal failure so resume is refused."""
        self._paused_handoff = None
        if isinstance(exc, Anomaly):
            self._resume_blocked_reason = f"the job ended in anomaly {exc.kind!r}"
        else:
            self._resume_blocked_reason = f"the job ended with {type(exc).__name__}"

    @property
    def observed(self) -> dict[tuple[StateName, StateName], ObservedEntry]:
        """Recorded transitions keyed by ``(source, target)``."""
        return self._store.observed

    @observed.setter
    def observed(self, value: dict[tuple[StateName, StateName], ObservedEntry]) -> None:
        self._store.observed = value

    def edges(
        self,
    ) -> tuple[set[tuple[StateName, StateName]], set[tuple[StateName, StateName]]]:
        """Return declared and dynamic edges."""
        return diagrams.edges(self.states, self._store.observed, self._expected_edges)

    def to_mermaid(self) -> str:
        """Render the machine as a Mermaid ``stateDiagram-v2``."""
        return diagrams.to_mermaid(
            self.name,
            self.states,
            self._store.observed,
            self._store,
            self._expected_edges,
        )

    def to_dot(self) -> str:
        """Render the machine as a Graphviz DOT digraph."""
        return diagrams.to_dot(
            self.name,
            self.states,
            self._store.observed,
            self._store,
            self._expected_edges,
        )

    def to_svg(self) -> str:
        """Render the machine as a standalone SVG, no dependencies."""
        return diagrams.to_svg(
            self.name,
            self.states,
            self._store.observed,
            self._store,
            self._expected_edges,
        )


def _expected_set(
    expected: StateName | Iterable[StateName] | None,
) -> set[StateName]:
    """Normalize an expectation argument to a set of state names."""
    if expected is None:
        return set()
    if isinstance(expected, str):
        return {expected}
    return set(expected)
