"""The synchronous machine and the surface both machines share."""

import logging
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Self, cast

from expect_observe.core import _Core, _RunState
from expect_observe.errors import Anomaly
from expect_observe.runtime import Runtime, _runtime_scope
from expect_observe.state import State, _detect_arity, _StateDefinition
from expect_observe.types import (
    Detection,
    Mode,
    ObservedEntry,
    ObservedEvidence,
    Paused,
    RunResult,
    UnknownState,
)

logger = logging.getLogger("expect_observe")


class _MachineBase:
    """Shared surface of both machines, delegating to the core.

    Attributes:
        name: Machine name, used as the diagram title.
        mode: ``"lenient"`` records undeclared transitions as dynamic;
            ``"strict"`` raises an anomaly for them.
        states: State instances by name, in the order given.
        store: Optional path of the JSON file holding observed
            transitions between jobs.
        max_acts_per_state: Budget of ``act()`` calls allowed in one
            state without an observed transition, or ``None`` for no
            budget, as a resting state in a perpetual machine needs.
        perpetual: Whether the machine runs without needing a final
            state, until the caller stops it.
        unknown_grace_cycles: Cycles with no matching state ridden
            through as a transient unknown before the ``unknown``
            anomaly. Zero raises on the first unknown cycle.
        reobserve_before_act: Whether each state's ``detect()`` runs
            again right before its ``act()``, aborting the action
            when the state no longer matches. On by default; a state
            overrides it with its own ``reobserve_before_act``.
        observed: Recorded transitions keyed by ``(source, target)``.
        evidence: Named ``detect()`` evidence from the last observation,
            keyed by state name.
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
        """Create the machine over a fresh decision core."""
        self._core = _Core(
            name,
            states,
            state_type,
            state_kind,
            mode=mode,
            store=store,
            max_acts_per_state=max_acts_per_state,
            perpetual=perpetual,
            unknown_grace_cycles=unknown_grace_cycles,
            reobserve_before_act=reobserve_before_act,
        )

    @property
    def name(self) -> str:
        """Machine name, used as the diagram title."""
        return self._core.name

    @property
    def mode(self) -> Mode:
        """How undeclared transitions are treated."""
        return self._core.mode

    @property
    def store(self) -> str | Path | None:
        """Path of the observed-transitions store, if configured."""
        return self._core.store

    @property
    def max_acts_per_state(self) -> int | None:
        """Act budget per continuous stay, or ``None`` when off."""
        return self._core.max_acts_per_state

    @property
    def unknown_grace_cycles(self) -> int:
        """Grace cycles for a transient unknown state."""
        return self._core.unknown_grace_cycles

    @property
    def reobserve_before_act(self) -> bool:
        """Whether states reobserve right before acting, by default."""
        return self._core.reobserve_before_act

    @property
    def perpetual(self) -> bool:
        """Whether the machine needs no final state."""
        return self._core.perpetual

    @property
    def states(self) -> dict[str, Any]:
        """State instances by name, in the order given."""
        return self._core.states

    @states.setter
    def states(self, value: dict[str, Any]) -> None:
        self._core.states = value

    @property
    def evidence(self) -> ObservedEvidence:
        """Named detector evidence from the most recent observation."""
        return self._core.evidence

    @evidence.setter
    def evidence(self, value: ObservedEvidence) -> None:
        self._core.evidence = value

    @property
    def observed(self) -> dict[tuple[str, str], ObservedEntry]:
        """Recorded transitions keyed by ``(source, target)``."""
        return self._core.observed

    @observed.setter
    def observed(self, value: dict[tuple[str, str], ObservedEntry]) -> None:
        self._core.observed = value

    def validate(self) -> Self:
        """Check the state definitions again, as construction did.

        Construction already validates, so this only matters after
        mutating ``states`` or a state's class attributes by hand.

        Returns:
            The machine itself, for chaining.

        Raises:
            ValueError: If a state definition cannot run as declared,
                for example a declared transition targeting an
                unknown state, or a sync state in an async machine.
        """
        self._core.validate()
        return self

    def edges(self) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
        """Return declared and dynamic edges.

        Returns:
            A pair of edge sets: declared transitions between real
            states, and observed transitions that were never
            declared. A ``"*"`` wildcard is generic permission, not
            a destination, so it appears in neither set and never
            expands into an edge per state; diagrams draw it once
            against an "any state" node.
        """
        return self._core.edges()

    def to_mermaid(self) -> str:
        """Render the machine as a Mermaid ``stateDiagram-v2``.

        Declared edges carry their labels, dynamic edges are annotated
        with their observed count, state labels and checks become
        aliases and notes, and final states point to ``[*]``.

        Returns:
            The diagram source.
        """
        return self._core.to_mermaid()

    def to_dot(self) -> str:
        """Render the machine as a Graphviz DOT digraph.

        Final states are double circles and dynamic edges are dashed.

        Returns:
            The diagram source.
        """
        return self._core.to_dot()

    def to_svg(self) -> str:
        """Render the machine as a standalone SVG, no dependencies.

        Layout is deterministic: breadth-first layers starting from
        states with no incoming edge. Declared edges are solid, dynamic
        edges dashed with their observed count, and final states get a
        double border.

        Returns:
            The SVG document.
        """
        return self._core.to_svg()


class Machine(_MachineBase):
    """A synchronous state machine following the observed state.

    Build it from :class:`State` instances, typically in a builder
    function that returns a fresh machine per job, then call
    :meth:`run` once, plus :meth:`resume` after each handoff pause.
    Each cycle observes the current state from the world, records any
    transition from the previously observed state, and calls the
    current state's ``act(world, ctx)``. The framework never calls a
    method on ``world``: it only hands the object to state instances,
    which may use whatever API it offers. The machine follows
    observed reality, never what the last action assumed: an
    ``Expect`` names the expected state, and only observation makes
    it the observed state.
    """

    def __init__(
        self,
        name: str,
        states: Iterable[State],
        mode: Mode = "lenient",
        store: str | Path | None = None,
        max_acts_per_state: int | None = 20,
        perpetual: bool = False,
        unknown_grace_cycles: int = 3,
        reobserve_before_act: bool = True,
    ) -> None:
        """Create a machine from synchronous state instances.

        Args:
            name: Machine name, used as the diagram title.
            states: Instances of :class:`State` subclasses, each with
                a unique, non-empty ``name`` class attribute. Async
                states are refused: sync and async never mix.
            mode: ``"lenient"`` or ``"strict"`` handling of undeclared
                transitions.
            store: Optional JSON file path for observed transitions,
                loaded now and rewritten on each recorded transition.
                Recreated machines sharing a store keep what earlier
                jobs learned.
            max_acts_per_state: Budget of ``act()`` calls in one state
                without an observed transition, before an
                ``act_budget`` anomaly. ``None`` turns the budget off,
                for a perpetual machine resting with ``Stay``.
            unknown_grace_cycles: Cycles with no matching state
                ridden through as a transient unknown before the
                ``unknown`` anomaly. Zero disables grace.
            reobserve_before_act: Run the current state's
                ``detect()`` again right before its ``act()``, so a
                world that changed between observation and action,
                a popup opening over the page for example, aborts
                the action and the cycle restarts observing the new
                reality, consuming no act budget. On by default.
                Turn it off machine-wide here, or per state with the
                state's own ``reobserve_before_act``, when a
                detector is expensive, costs a network round trip,
                has side effects, or the world changes so fast that
                aborted actions loop. Detectors are meant to be
                cheap and pure by design, since they already run
                every cycle.
            perpetual: Run without needing a final state. The job

                ends when the caller stops it, at a final state if one
                is reached, or on ``Done``. Guards stay as configured:
                turn each one off explicitly where resting is
                legitimate, with ``max_acts_per_state=None`` here,
                ``timeout=None`` on the resting state, and
                ``max_cycles=None`` on :meth:`run`.

        Raises:
            ValueError: If the definition cannot run as declared: an
                empty machine name, no states, a state that is not a
                :class:`State` instance, an empty or duplicated state
                name, a handoff state without ``need``, a transition
                to an unknown state, a timeout that is not positive
                or ``None``, no final state outside perpetual mode,
                an unknown mode, or a non-positive act budget.
        """
        super().__init__(
            name,
            states,
            State,
            "State",
            mode=mode,
            store=store,
            max_acts_per_state=max_acts_per_state,
            perpetual=perpetual,
            unknown_grace_cycles=unknown_grace_cycles,
            reobserve_before_act=reobserve_before_act,
        )

    def candidates(self, world: Any, ctx: Any = None) -> list[str]:
        """Return every state whose ``detect()`` matches the world.

        A state whose ``detect()`` raises is treated as not matching.
        Named evidence returned by ``detect()`` is kept in
        :attr:`evidence` for inspection.

        Args:
            world: The observed object passed to each ``detect()``.
                The framework calls no method on it.
            ctx: Context passed to Mealy detectors, ``detect(world,
                ctx)``. Moore detectors receive only the world.

        Returns:
            Matching state names, in the order states were given.
        """
        collected = {
            name: self._detect_one(state, world, ctx)
            for name, state in self.states.items()
        }
        return self._core.candidates_from_evidence(collected)

    def _candidates(self, world: Any, ctx: Any, run: _RunState) -> list[str]:
        """Candidates inside a run, each detector seeing its runtime."""
        collected = {
            name: self._detect_one(
                state, world, ctx, self._core.runtime_snapshot(run, name)
            )
            for name, state in self.states.items()
        }
        return self._core.candidates_from_evidence(collected)

    def _detect_one(
        self,
        state: State,
        world: Any,
        ctx: Any,
        runtime: Runtime | None = None,
    ) -> Detection | None:
        """Run one detector; a raising detector simply does not match.

        Inside a run the detector reads its cycle through
        :func:`get_runtime`; outside one there is no snapshot and
        the call raises :class:`NoActiveRun` in the detector.
        """
        try:
            detect = cast("Callable[..., Any]", state.detect)
            if runtime is None:
                if _detect_arity(detect) >= 2:
                    return cast("Detection", detect(world, ctx))
                return cast("Detection", detect(world))
            with _runtime_scope(runtime):
                if _detect_arity(detect) >= 2:
                    return cast("Detection", detect(world, ctx))
                return cast("Detection", detect(world))
        except Exception:  # a raising detector simply does not match
            return None

    def _still_observed(
        self, current: str, world: Any, ctx: Any, run: _RunState
    ) -> bool:
        """Reobserve ``current`` right before its ``act()``.

        True means the state still matches and the action may run.
        False means the world moved on: the action is aborted and
        the cycle restarts from a fresh observation.
        """
        runtime = self._core.runtime_snapshot(run, current, expected=run.cycle_expected)
        result = self._detect_one(self.states[current], world, ctx, runtime)
        return self._core.record_detection(current, result)

    def infer(
        self,
        world: Any,
        last: str | None = None,
        expected: str | Iterable[str] | None = None,
        ctx: Any = None,
    ) -> str:
        """Observe the current state. The world decides.

        Exactly one candidate confirms itself as the observed state.
        With several candidates, history breaks the tie: candidates
        reachable from ``last`` by a declared or observed transition,
        or equal to ``last``, are kept; a single expected destination wins among
        them, and a single survivor becomes the observed state.

        Args:
            world: The observed object passed to each ``detect()``.
            last: Last observed state, if any.
            expected: Expected destinations from the last action,
                if any.
            ctx: Context passed to Mealy detectors.

        Returns:
            The observed state name.

        Raises:
            Anomaly: ``unknown`` when no detector matches, ``ambiguous``
                when history cannot break the tie.
        """
        return self._core.decide(self.candidates(world, ctx), last, expected)

    def observe(
        self,
        world: Any,
        last: str | None = None,
        expected: str | Iterable[str] | None = None,
        ctx: Any = None,
    ) -> str:
        """Return the observed state, applying the uniqueness guard.

        This is the preferred name for :meth:`infer`, kept as an alias
        so existing callers keep working. The expectation only
        guides tie-breaking: the observed state is what detection
        confirms in the world.

        Args:
            world: The observed object passed to each ``detect()``.
            last: Last observed state, if any.
            expected: Expected destinations from the last action,
                if any.
            ctx: Context passed to Mealy detectors.

        Returns:
            The observed state name.

        Raises:
            Anomaly: ``unknown`` when no detector matches, ``ambiguous``
                when history cannot break the tie.
        """
        return self.infer(world, last, expected, ctx)

    def run(
        self,
        world: Any,
        ctx: Any,
        poll: float = 3.0,
        on_anomaly: Callable[[Anomaly], None] | None = None,
        max_cycles: int | None = 1000,
        should_stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        on_handoff: Callable[[Paused], bool] | None = None,
        on_unknown: Callable[[UnknownState], None] | None = None,
    ) -> RunResult:
        """Run cycles until a final state, ``Done``, a stop, or an anomaly.

        A machine carries one job: the job is spent the moment this
        method starts, even when it ends in an anomaly, and a second
        call raises :class:`MachineAlreadyRan`, including while the
        job is paused at a handoff. Build a fresh machine for another
        job, typically by calling the builder again. The pause inside
        the job continues through :meth:`resume`.

        Each cycle observes the current state, records the transition
        from the previously observed state, reobserves the current
        state right before acting unless that is turned off, and
        calls ``act(world, ctx)``. A reobservation that no longer
        matches aborts the action without consuming act budget, and
        the cycle restarts at once observing the new reality. An
        ``Expect`` names acceptable destinations, one or several for
        a branch, combined with ``or`` if wished: it guides the next
        observation and, in strict mode, every destination must be
        declared, by name or by a ``"*"`` wildcard transition
        permitting any valid state, and landing outside both the
        expected set and the declared transitions is an
        ``undeclared`` anomaly. The wildcard never validates an
        invented name. ``Stay``
        is exact sugar for expecting the current state. ``None``,
        including no return, expects nothing and accepts any
        destination. ``Done`` ends the job, except in a
        ``handoff`` state, where it pauses the job: the machine
        declares the pause and the state's ``need``, and the caller
        decides the channel and the wait. Without ``on_handoff`` the
        call returns :class:`Paused` and :meth:`resume` continues
        later. With it, the callback resolves the pause inside this
        call. The machine knows no channel and no human time.

        A perpetual machine needs no final state: it cycles and rests
        until the caller stops it, still within this single job, with
        handoff pauses resumed the same way. The stop is checked
        after each observation, before ``act()``, so a stopped job
        returns :class:`Finished` in the last observed state and
        never acts on the way out. Anomalies raise in perpetual mode
        exactly as in a finite job.

        Args:
            world: The observed object passed to ``detect()`` and
                ``act()``. The framework calls no method on it: a
                browser page, a robot handle, a file, or an API
                client are all equally fine.
            ctx: Context shared with detectors and actions. A stop
                signal may travel in it: a truthy ``"should_stop"`` or
                ``"stop"`` key in a dict context, or a truthy
                ``should_stop`` or ``stop`` attribute on an object
                context, ends the job like ``should_stop`` does.
            poll: Seconds to pause between cycles, handed to
                ``sleep``.
            on_anomaly: Optional callback invoked with each observation
                anomaly before it is re-raised, for example to capture
                a screenshot for debugging.
            max_cycles: Hard cap on cycles before an anomaly. ``None``
                turns the cap off, for a perpetual job bounded by the
                stop signal instead.
            should_stop: Optional callable checked after each
                observation. Returning true ends the job cleanly.
                This is the normal way to stop a perpetual machine,
                for example from a signal handler flag or a queue
                shutdown.
            sleep: Pause callback called with ``poll`` seconds
                between cycles. The default is :func:`time.sleep`.
                Pass a world-specific pause when waiting must pump
                that world's event loop, for example a browser
                page's own timed wait. The framework itself knows
                no page API.
            on_handoff: Optional callback invoked with the
                :class:`Paused` declaration when a handoff state
                pauses the job. It owns the channel and the wait:
                message the human, block, poll, then put the answer
                where the states read it, usually ``ctx``, and return
                true to continue the job inside this call, with the
                act budget and timeout clock fresh and the state
                rediscovered by observation. Returning false leaves
                the job paused: this call returns the
                :class:`Paused` and :meth:`resume` continues later.
                Without a callback every handoff pause returns
                :class:`Paused` at once.
            on_unknown: Optional callback invoked once per unknown
                episode, on its first cycle, with the
                :class:`UnknownState` declaration. Without it the
                episode warns on the ``expect_observe`` logger. Either
                way the job rides through up to
                ``unknown_grace_cycles`` unknown cycles before the
                ``unknown`` anomaly.

        Returns:
            :class:`Finished` with the ending state, or
            :class:`Paused` with the handoff state and its declared
            need when the job paused there.

        Raises:
            MachineAlreadyRan: If this machine already ran, including
                while paused at a handoff.
            Anomaly: On unknown observation past the grace cycles,
                ambiguous observation, state timeout,
                act budget exhaustion, an undeclared transition in
                strict mode, or exceeding ``max_cycles``.
            ValueError: If ``max_cycles`` is not positive or ``poll``
                is negative.
        """
        run = self._core.begin_run(poll, max_cycles)
        return self._execute(
            world,
            ctx,
            poll,
            on_anomaly,
            max_cycles,
            should_stop,
            sleep,
            on_handoff,
            on_unknown,
            run,
        )

    def resume(
        self,
        world: Any,
        ctx: Any,
        poll: float = 3.0,
        on_anomaly: Callable[[Anomaly], None] | None = None,
        max_cycles: int | None = 1000,
        should_stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        on_handoff: Callable[[Paused], bool] | None = None,
        on_unknown: Callable[[UnknownState], None] | None = None,
    ) -> RunResult:
        """Continue a job paused at a handoff state.

        A handoff is a pause, not an ending: when a ``handoff``
        state's ``act()`` returns ``Done()``, the call returns
        :class:`Paused` declaring the state and its ``need``, and
        the caller does whatever the human step needs, such as
        collecting a code into ``ctx``, through whatever channel and
        wait it chooses. ``resume()`` then continues the same job on
        the same state instances, so what ``self`` carries survives
        the pause. Several handoffs in one job are fine: each pause
        takes its own ``resume()``, or an ``on_handoff`` callback
        resolves it inside the call.

        The first observation rediscovers the current state from the
        world instead of assuming the handoff state still holds, and
        a change since the pause is recorded as an observed
        transition from the handoff state, store included. The act
        budget and the state timeout clock start fresh, so time
        spent waiting on the human never counts against the job.

        Args:
            world: The observed object, as in :meth:`run`. It may be
                the same object or a fresh handle on the same world.
            ctx: Context shared with detectors and actions, usually
                the run context updated with the human input.
            poll: Seconds to pause between cycles, handed to
                ``sleep``.
            on_anomaly: Optional callback invoked with each observation
                anomaly before it is re-raised.
            max_cycles: Hard cap on cycles in this resumed stretch.
                ``None`` turns the cap off.
            should_stop: Optional callable checked after each
                observation. Returning true ends the job cleanly and
                forfeits any later resume.
            sleep: Pause callback called with ``poll`` seconds
                between cycles, as in :meth:`run`.
            on_handoff: Optional callback resolving a further handoff
                pause inside this call, as in :meth:`run`. Returning
                false, or no callback, returns :class:`Paused` again.
            on_unknown: Optional unknown-episode callback, as in
                :meth:`run`.

        Returns:
            :class:`Finished` with the ending state, or
            :class:`Paused` when the job pauses at the next handoff.

        Raises:
            ResumeNotAllowed: If the job is not paused at a handoff:
                it never ran, ended at a final state or ``Done``
                outside a handoff, raised an anomaly, or was stopped.
            Anomaly: As in :meth:`run`.
            ValueError: If ``max_cycles`` is not positive or ``poll``
                is negative. The pause survives a rejected argument.
        """
        run = self._core.begin_resume(poll, max_cycles)
        return self._execute(
            world,
            ctx,
            poll,
            on_anomaly,
            max_cycles,
            should_stop,
            sleep,
            on_handoff,
            on_unknown,
            run,
        )

    def _execute(
        self,
        world: Any,
        ctx: Any,
        poll: float,
        on_anomaly: Callable[[Anomaly], None] | None,
        max_cycles: int | None,
        should_stop: Callable[[], bool] | None,
        sleep: Callable[[float], None],
        on_handoff: Callable[[Paused], bool] | None,
        on_unknown: Callable[[UnknownState], None] | None,
        run: _RunState,
    ) -> RunResult:
        """Sync loop: collect evidence, act, callback, sleep.

        Every decision comes from the shared core; this loop only
        does what is synchronous by nature.
        """
        core = self._core
        try:
            while max_cycles is None or run.cycles < max_cycles:
                run.cycles += 1
                try:
                    observed = core.observation(run, self._candidates(world, ctx, run))
                except Anomaly as e:
                    if on_anomaly:
                        on_anomaly(e)
                    raise
                if isinstance(observed, UnknownState):
                    if observed.cycles == 1:
                        if on_unknown is not None:
                            on_unknown(observed)
                        else:
                            logger.warning("%s", observed.message)
                    sleep(poll)
                    continue
                current = observed
                core.observe_decision(run, current)
                finished = core.pre_act(run, current, ctx, should_stop)
                if finished is not None:
                    return finished
                if core.reobserve_enabled(current) and not self._still_observed(
                    current, world, ctx, run
                ):
                    # The world changed between observation and
                    # action: never act on a stale state, consume no
                    # budget, and restart observing at once.
                    continue
                core.act_guard(run, current)
                runtime = core.runtime_snapshot(
                    run, current, expected=run.cycle_expected
                )
                with _runtime_scope(runtime):
                    outcome = self.states[current].act(world, ctx)
                decision = core.act_decision(run, current, outcome)
                if isinstance(decision, Paused):
                    if on_handoff is not None and on_handoff(decision):
                        core.handoff_resolved(run)
                        continue
                    return core.pause(decision)
                if decision is not None:
                    return decision
                sleep(poll)
            raise Anomaly("max_cycles", str(max_cycles))
        except BaseException as exc:
            core.fail(exc)
            raise
