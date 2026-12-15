"""The pure decision core shared by the sync and async machines."""

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from expect_observe import diagrams
from expect_observe.errors import Anomaly, MachineAlreadyRan, ResumeNotAllowed
from expect_observe.state import _StateDefinition
from expect_observe.store import _Store
from expect_observe.types import (
    Detection,
    Done,
    Evidence,
    Expect,
    Finished,
    Mode,
    ObservedEntry,
    ObservedEvidence,
    Paused,
    RunResult,
    Stay,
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

    last: str | None = None
    expected: str | None = None
    deadline: float | None = None
    acts: dict[str, int] = field(default_factory=dict)
    cycles: int = 0
    entered: bool = False
    unknown_cycles: int = 0
    unknown_episode: UnknownState | None = None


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
    ) -> None:
        """Create the core, validating the definition as machines do."""
        validate_machine_args(
            name, mode, max_acts_per_state, unknown_grace_cycles, reobserve_before_act
        )
        self.name = name
        self.mode = mode
        self.store = store
        self.max_acts_per_state = max_acts_per_state
        self.perpetual = perpetual
        self.unknown_grace_cycles = unknown_grace_cycles
        self.reobserve_before_act = reobserve_before_act
        self._state_type = state_type
        self._state_kind = state_kind
        self.states = validate_states(
            list(states), state_type, state_kind, perpetual, name
        )
        self.evidence: ObservedEvidence = {}
        self._store = _Store(store)
        self._unknown_episodes: list[UnknownState] = []
        self._ran = False
        self._paused_handoff: str | None = None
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
        self, collected: Mapping[str, Detection | None]
    ) -> list[str]:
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

    def record_detection(self, name: str, result: Detection | None) -> bool:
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

    def reobserve_enabled(self, current: str) -> bool:
        """Report whether ``current`` reobserves before acting.

        The state's own setting wins; ``None`` inherits the
        machine-wide flag, which defaults to on.
        """
        setting = self.states[current].reobserve_before_act
        return self.reobserve_before_act if setting is None else setting

    def decide(self, cands: list[str], last: str | None, expected: str | None) -> str:
        """Decide the observed state from candidates and history.

        Exactly one candidate confirms itself. With several, history
        breaks the tie: candidates reachable from ``last`` by a
        declared or observed transition, or equal to ``last``, are
        kept; the expected state wins among them, and a single
        survivor becomes the observed state.
        """
        if not cands:
            raise Anomaly("unknown", "no detect() matched")
        if len(cands) == 1:
            return cands[0]
        reachable: set[str] = set()
        if last in self.states:
            reachable |= set(self.states[last].transitions)
            reachable |= {t for (f, t) in self._store.observed if f == last}
            reachable.add(last)
        narrowed = [c for c in cands if c in reachable]
        if expected is not None and expected in narrowed:
            return expected
        if len(narrowed) == 1:
            return narrowed[0]
        raise Anomaly("ambiguous", f"candidates={cands} last={last}")

    def observation(self, run: _RunState, cands: list[str]) -> str | UnknownState:
        """Decide one cycle's observation, with unknown grace.

        A valid candidate closes any unknown episode and is decided
        normally. No candidate consumes one grace cycle and returns
        the :class:`UnknownState` declaration for the loop to report
        once per episode; past the grace budget it raises the
        ``unknown`` anomaly with the evidence. Zero grace raises on
        the first unknown cycle.
        """
        if cands:
            if run.unknown_episode is not None:
                self._close_unknown_episode(run)
            return self.decide(cands, run.last, run.expected)
        run.unknown_cycles += 1
        unknown = UnknownState(
            previous=run.last,
            expected=run.expected,
            cycles=run.unknown_cycles,
            grace_cycles=self.unknown_grace_cycles,
            evidence={k: dict(v) for k, v in self.evidence.items()},
            message=self._unknown_message(run),
        )
        if run.unknown_episode is None:
            run.unknown_episode = unknown
        else:
            run.unknown_episode = unknown
        if run.unknown_cycles > self.unknown_grace_cycles:
            self._close_unknown_episode(run)
            raise Anomaly("unknown", unknown.message)
        return unknown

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
        run.deadline = None
        run.acts = {}

    def observe_decision(self, run: _RunState, current: str) -> None:
        """Record entering ``current``: transition, clock, budget."""
        if current == run.last and run.entered:
            return
        if run.last is not None and current != run.last:
            self._store.record(run.last, current, self.states)
        run.last = current
        run.entered = True
        run.expected = None
        timeout = self.states[current].timeout
        run.deadline = None if timeout is None else time.time() + timeout
        # The budget bounds one continuous stay in a state, so an
        # observed transition, and a resume, start a fresh count. A
        # perpetual machine cycling between states is bounded per
        # visit, never by its total history, and a handoff pause
        # never eats budget.
        run.acts[current] = 0

    def pre_act(
        self,
        run: _RunState,
        current: str,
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

    def act_guard(self, run: _RunState, current: str) -> None:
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
        self, run: _RunState, current: str, result: Expect | Stay | Done
    ) -> RunResult | None:
        """Decide what an ``act()`` outcome means for the job.

        ``None`` means keep cycling. A :class:`Paused` is a declared
        handoff pause the loop may still resolve through its
        callback before recording it with :meth:`pause`.
        """
        state = self.states[current]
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
        if isinstance(result, Expect):
            if result.target not in state.transitions and self.mode == "strict":
                raise Anomaly(
                    "undeclared",
                    f"{current} -> {result.target} is not declared",
                )
            run.expected = result.target
        return None

    def pause(self, paused: Paused) -> Paused:
        """Record an unresolved handoff pause for a later resume."""
        self._paused_handoff = paused.state
        self._resume_blocked_reason = "the job is paused"
        return paused

    def handoff_resolved(self, run: _RunState) -> None:
        """Reset budget and clock after an inline handoff resolution."""
        run.entered = False
        run.expected = None
        run.deadline = None
        run.acts = {}

    def finish(self, current: str, reason: str) -> Finished:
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
    def observed(self) -> dict[tuple[str, str], ObservedEntry]:
        """Recorded transitions keyed by ``(source, target)``."""
        return self._store.observed

    @observed.setter
    def observed(self, value: dict[tuple[str, str], ObservedEntry]) -> None:
        self._store.observed = value

    def edges(self) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
        """Return declared and dynamic edges."""
        return diagrams.edges(self.states, self._store.observed)

    def to_mermaid(self) -> str:
        """Render the machine as a Mermaid ``stateDiagram-v2``."""
        return diagrams.to_mermaid(
            self.name, self.states, self._store.observed, self._store
        )

    def to_dot(self) -> str:
        """Render the machine as a Graphviz DOT digraph."""
        return diagrams.to_dot(
            self.name, self.states, self._store.observed, self._store
        )

    def to_svg(self) -> str:
        """Render the machine as a standalone SVG, no dependencies."""
        return diagrams.to_svg(
            self.name, self.states, self._store.observed, self._store
        )
