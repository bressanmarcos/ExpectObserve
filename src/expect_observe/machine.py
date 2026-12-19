"""The synchronous machine and the surface both machines share."""

import logging
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Self, cast

from expect_observe._collector import _Collector
from expect_observe.core import _Core, _CycleRecord, _RunState
from expect_observe.errors import Anomaly
from expect_observe.runtime import Runtime, _runtime_scope
from expect_observe.state import State, _detect_arity, _StateDefinition
from expect_observe.types import (
    Cycle,
    Detection,
    MachineSnapshot,
    Mode,
    Observation,
    ObservedEntry,
    ObservedEvidence,
    Paused,
    RunResult,
    StateName,
    UnknownState,
    _outcome_label,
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
        near_miss_max_missing: Most failed checks a state may have
            and still be named a near miss on an ``unknown`` or
            ``ambiguous`` anomaly, given at least one check held.
            Default 1; zero turns near misses off.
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
        near_miss_max_missing: int = 1,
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
            near_miss_max_missing=near_miss_max_missing,
        )
        self._run_id: str | None = None
        self._dashboard_seq = 0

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
    def near_miss_max_missing(self) -> int:
        """Most failed checks a near miss may carry; zero is off."""
        return self._core.near_miss_max_missing

    @property
    def perpetual(self) -> bool:
        """Whether the machine needs no final state."""
        return self._core.perpetual

    @property
    def states(self) -> dict[StateName, Any]:
        """State instances by name, in the order given."""
        return self._core.states

    @states.setter
    def states(self, value: dict[StateName, Any]) -> None:
        self._core.states = value

    @property
    def evidence(self) -> ObservedEvidence:
        """Named detector evidence from the most recent observation."""
        return self._core.evidence

    @evidence.setter
    def evidence(self, value: ObservedEvidence) -> None:
        self._core.evidence = value

    @property
    def observed(self) -> dict[tuple[StateName, StateName], ObservedEntry]:
        """Recorded transitions keyed by ``(source, target)``."""
        return self._core.observed

    @observed.setter
    def observed(self, value: dict[tuple[StateName, StateName], ObservedEntry]) -> None:
        self._core.observed = value

    @property
    def run_id(self) -> str | None:
        """Identity of this job on a dashboard, if watching was turned on.

        Generated the first time ``run()`` or ``resume()`` is called
        with ``dashboard`` set, then reused for the rest of the job,
        including ``resume()``. ``None`` while watching is off.
        """
        return self._run_id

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

    def snapshot(self) -> MachineSnapshot:
        """Return the declared shape as frozen serializable data.

        States with name, label, checks, priority, final, and
        handoff; declared transitions with their labels, wildcard
        permission included as a ``"*"`` target; and the mode,
        perpetual flag, and near-miss sensitivity a consumer of
        the definition needs. No state instance, detector, action,
        world, or context travels with it, and
        ``json.dumps(asdict(snapshot))`` serializes it as it
        stands, so a test, a diagram, an auditor, or a watcher
        consumes the definition without knowing the machine, and
        the machine knows none of them. Observed and dynamic
        transitions are not in it, only declared ones.

        Returns:
            The frozen :class:`MachineSnapshot` of the definition
            at call time. Mutating a state afterwards does not
            change a snapshot already taken.

        Raises:
            ValueError: If the definition was mutated into a shape
                that cannot run as declared, as in
                :meth:`validate`.
        """
        return self._core.snapshot()

    def edges(
        self,
    ) -> tuple[set[tuple[StateName, StateName]], set[tuple[StateName, StateName]]]:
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

    def _assign_run_id(self, run_id: str) -> None:
        """Store the job's dashboard id the first time it is needed."""
        if self._run_id is None:
            self._run_id = run_id

    def _dashboard_sequence(self) -> int:
        """Last dashboard sequence reported for this job."""
        return self._dashboard_seq

    def _note_dashboard_seq(self, seq: int) -> None:
        """Remember how far reporting got, so a later stretch continues."""
        if seq > self._dashboard_seq:
            self._dashboard_seq = seq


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
        near_miss_max_missing: int = 1,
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
            near_miss_max_missing: Sensitivity of the near-miss
                summary on ``unknown`` and ``ambiguous`` anomalies:
                a state with at least one check held and at most
                this many failed is named in
                ``Anomaly.near_misses`` with the labels that did
                not hold. Default 1 names the state that failed by
                one condition; raise it for more context, or pass
                zero to turn the summary off.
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
            near_miss_max_missing=near_miss_max_missing,
        )

    def candidates(self, world: Any, ctx: Any = None) -> list[StateName]:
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

    def _candidates(
        self,
        world: Any,
        ctx: Any,
        run: _RunState,
        record: _CycleRecord | None = None,
    ) -> list[StateName]:
        """Candidates inside a run, each detector seeing its runtime.

        With a cycle record, each detector is timed into it and a
        raising detector leaves its error type name there. Without
        one, nothing is timed or copied.
        """
        collected: dict[StateName, Detection | None] = {}
        for name, state in self.states.items():
            runtime = self._core.runtime_snapshot(run, name)
            if record is None:
                collected[name] = self._detect_one(state, world, ctx, runtime)
            else:
                started = time.perf_counter()
                collected[name] = self._detect_one(
                    state, world, ctx, runtime, record, name
                )
                record.detect_ms[name] = (time.perf_counter() - started) * 1000
        return self._core.candidates_from_evidence(collected)

    def _detect_one(
        self,
        state: State,
        world: Any,
        ctx: Any,
        runtime: Runtime | None = None,
        record: _CycleRecord | None = None,
        name: StateName = "",
    ) -> Detection | None:
        """Run one detector; a raising detector simply does not match.

        Inside a run the detector reads its cycle through
        :func:`get_runtime`; outside one there is no snapshot and
        the call raises :class:`NoActiveRun` in the detector. With
        a cycle record, a raising detector also leaves its error
        type name in the record, and nowhere else: the exception
        message never enters a cycle.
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
        except Exception as exc:  # a raising detector simply does not match
            if record is not None:
                record.detector_errors[name] = type(exc).__name__
            return None

    def _still_observed(
        self,
        current: StateName,
        world: Any,
        ctx: Any,
        run: _RunState,
        record: _CycleRecord | None = None,
    ) -> bool:
        """Reobserve ``current`` right before its ``act()``.

        True means the state still matches and the action may run.
        False means the world moved on: the action is aborted and
        the cycle restarts from a fresh observation. With a cycle
        record, the reobservation time adds to the state's
        ``detect_ms`` entry and a raising detector leaves its
        error type name in the record.
        """
        runtime = self._core.runtime_snapshot(run, current, expected=run.cycle_expected)
        if record is None:
            result = self._detect_one(self.states[current], world, ctx, runtime)
        else:
            started = time.perf_counter()
            result = self._detect_one(
                self.states[current], world, ctx, runtime, record, current
            )
            elapsed = (time.perf_counter() - started) * 1000
            record.detect_ms[current] = record.detect_ms.get(current, 0.0) + elapsed
        return self._core.record_detection(current, result)

    def _emit_cycle(
        self,
        collector: _Collector | None,
        record: _CycleRecord | None,
    ) -> None:
        """Hand one finished cycle to the callback, exactly once.

        Marked emitted before the call, so a callback that raises
        is never retried: it ends the run, loudly, instead of a
        journal silently missing cycles. A job that ends this way
        cannot resume, like any other failure inside the loop.
        """
        if (
            collector is None
            or not collector.has("cycle")
            or record is None
            or record.emitted
        ):
            return
        record.emitted = True
        collector.emit("cycle", record.build(self.name))

    def _emit_observation(
        self,
        collector: _Collector | None,
        run: _RunState,
        candidates: tuple[StateName, ...],
    ) -> None:
        """Hand one observation to the callback, pre-act.

        Every observation reports, confirmed, unknown, or
        ambiguous: the surviving candidates say which, and the
        evidence and near misses travel either way. Only when the
        caller passed ``on_observe`` is anything copied or built.
        A callback that raises ends the run, like ``on_cycle``: a
        watcher failing silently is worse than a run failing
        loudly, and the action never runs on a cycle whose
        observation could not be reported.
        """
        if collector is None or not collector.has("observe"):
            return
        collector.emit(
            "observe",
            Observation(
                machine=self.name,
                cycle=run.cycles,
                candidates=candidates,
                evidence={
                    name: dict(checks) for name, checks in self._core.evidence.items()
                },
                expected=run.expected,
                near_misses=self._core.near_misses(),
            ),
        )

    def infer(
        self,
        world: Any,
        last: StateName | None = None,
        expected: StateName | Iterable[StateName] | None = None,
        ctx: Any = None,
    ) -> StateName:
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
        last: StateName | None = None,
        expected: StateName | Iterable[StateName] | None = None,
        ctx: Any = None,
    ) -> StateName:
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
        on_cycle: Callable[[Cycle], None] | None = None,
        on_observe: Callable[[Observation], None] | None = None,
        dashboard: bool | int | str | None = None,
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
            on_cycle: Optional callback invoked once per cycle with
                the frozen :class:`Cycle` record of that turn:
                observed state, candidates, evidence, expectation,
                outcome, detector times and error type names, and
                action time. It fires on every way out of a cycle,
                unknown, aborted reobservation, final, paused, and
                anomaly included, before ``on_unknown``,
                ``on_anomaly``, ``on_handoff``, and the pause
                between cycles. Writing a journal from it is the
                caller's job; the library opens no file. Without a
                callback nothing is timed, copied, or built. A
                callback that raises ends the run and is never
                retried.
            on_observe: Optional callback invoked once per
                observation with the frozen :class:`Observation`,
                after the evidence is decided and before ``act()``
                runs, so a watcher shows the current state, or the
                lack of one, without waiting for the cycle to
                finish. Every turn reports: the surviving
                candidates say which, none for unknown, one for
                the confirmed state, several still tied for
                ambiguous, with evidence and near misses attached
                either way, and ``kind`` and ``observed`` derived
                from the candidates. It fires for final and
                stopped cycles too, before reobservation, which
                may still abort the action when the state is
                already gone, and before an anomaly the turn
                earned is raised. Without a callback nothing is
                copied or built. A callback that raises ends the
                run before the action, like ``on_cycle``.
            dashboard: Where to show this run. ``None`` or ``False``
                leaves watching off: the dashboard package is not
                imported and the run pays nothing for it. ``True``
                starts a local dashboard on the default port, prints
                its URL once, and does not open a browser. If that
                port is taken, :class:`DashboardPortInUse` is raised
                and the run does not start. Another port is not
                chosen. ``0``, or a URL whose port is ``0``, is the
                request that takes any free port. A URL reports to a
                dashboard that is already running, for example the
                default local URL printed when ``dashboard=True``.
                Several executions may report to that same host.
                The server separates them
                by ``run_id``. The declared snapshot is sent
                automatically. ``on_observe`` and ``on_cycle`` still
                run: the caller's callback and the dashboard are
                both called, and the first exception is raised again
                after both. The ``run_id`` is generated the first
                time watching is on, stored on the machine, and
                reused by :meth:`resume`. Each call builds its own
                reporter and closes it when the call ends, including
                an anomaly or any other exception, flushing with a
                short timeout. A shared dashboard stays up. Only
                this call's queue closes. If the dashboard extra is
                not installed, :class:`DashboardNotInstalled` is
                raised and the run does not start.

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
            DashboardNotInstalled: If ``dashboard`` is set and the
                extra is not installed. The run does not start.
            DashboardPortInUse: If ``dashboard`` asked for a local
                port that is already taken. The run does not start.
            ValueError: If ``max_cycles`` is not positive, ``poll``
                is negative, or ``dashboard`` is a negative port or
                a URL that is not http or https.
            TypeError: If ``dashboard`` is not a bool, a port, or a
                URL.
        """
        url = _dashboard_url(dashboard)
        bound = None
        try:
            run = self._core.begin_run(poll, max_cycles)
            if url is not None:
                from expect_observe.watch import open_sync_dashboard

                bound = open_sync_dashboard(self, url, on_observe, on_cycle)
            collector = _Collector.create(
                on_anomaly,
                on_handoff,
                on_unknown,
                bound.on_cycle if bound is not None else on_cycle,
                bound.on_observe if bound is not None else on_observe,
            )
            return self._execute(
                world,
                ctx,
                poll,
                max_cycles,
                should_stop,
                sleep,
                collector,
                run,
            )
        finally:
            if bound is not None:
                bound.close()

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
        on_cycle: Callable[[Cycle], None] | None = None,
        on_observe: Callable[[Observation], None] | None = None,
        dashboard: bool | int | str | None = None,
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
            on_cycle: Optional per-cycle callback, as in
                :meth:`run`. Cycle numbering restarts in this
                stretch.
            on_observe: Optional per-observation callback, as in
                :meth:`run`. Cycle numbering restarts in this
                stretch.
            dashboard: As in :meth:`run`. The ``run_id`` generated
                on the first watched stretch is reused, so this
                pause and the continuation are one execution. This
                stretch gets its own reporter, closed when the call
                ends. The shared dashboard stays up.

        Returns:
            :class:`Finished` with the ending state, or
            :class:`Paused` when the job pauses at the next handoff.

        Raises:
            ResumeNotAllowed: If the job is not paused at a handoff:
                it never ran, ended at a final state or ``Done``
                outside a handoff, raised an anomaly, or was stopped.
            Anomaly: As in :meth:`run`.
            DashboardNotInstalled: As in :meth:`run`. The pause
                survives a missing extra.
            DashboardPortInUse: As in :meth:`run`. The pause survives
                a taken port.
            ValueError: If ``max_cycles`` is not positive, ``poll``
                is negative, or ``dashboard`` is not a usable target.
                The pause survives a rejected argument.
            TypeError: If ``dashboard`` is not a bool, a port, or a
                URL. The pause survives a rejected argument.
        """
        url = _dashboard_url(dashboard)
        bound = None
        try:
            run = self._core.begin_resume(poll, max_cycles)
            if url is not None:
                from expect_observe.watch import open_sync_dashboard

                bound = open_sync_dashboard(self, url, on_observe, on_cycle)
            collector = _Collector.create(
                on_anomaly,
                on_handoff,
                on_unknown,
                bound.on_cycle if bound is not None else on_cycle,
                bound.on_observe if bound is not None else on_observe,
            )
            return self._execute(
                world,
                ctx,
                poll,
                max_cycles,
                should_stop,
                sleep,
                collector,
                run,
            )
        finally:
            if bound is not None:
                bound.close()

    def _execute(
        self,
        world: Any,
        ctx: Any,
        poll: float,
        max_cycles: int | None,
        should_stop: Callable[[], bool] | None,
        sleep: Callable[[float], None],
        collector: _Collector | None,
        run: _RunState,
    ) -> RunResult:
        """Sync loop: collect evidence, act, callback, sleep.

        Every decision comes from the shared core; this loop only
        does what is synchronous by nature. With ``on_cycle``, each
        turn fills a cycle record as it unfolds and emits it exactly
        once on every way out, before the other callbacks and the
        pause between cycles. Without it, no record exists and
        nothing is timed or copied.
        """
        core = self._core
        try:
            while max_cycles is None or run.cycles < max_cycles:
                run.cycles += 1
                record = (
                    _CycleRecord(cycle=run.cycles, expected=run.expected)
                    if collector is not None and collector.has("cycle")
                    else None
                )
                try:
                    candidates = self._candidates(world, ctx, run, record)
                    if record is not None:
                        record.candidates = tuple(candidates)
                        record.evidence = {
                            name: dict(checks) for name, checks in core.evidence.items()
                        }
                    decision = core.observation(run, candidates)
                    if record is not None:
                        record.observed = decision.current
                    self._emit_observation(collector, run, decision.candidates)
                    if decision.anomaly is not None:
                        self._emit_cycle(collector, record)
                        if collector is not None:
                            collector.emit_if_truthy("anomaly", decision.anomaly)
                        raise decision.anomaly
                    if decision.unknown is not None:
                        self._emit_cycle(collector, record)
                        if decision.unknown.cycles == 1:
                            if collector is not None and collector.has("unknown"):
                                collector.emit("unknown", decision.unknown)
                            else:
                                logger.warning("%s", decision.unknown.message)
                        sleep(poll)
                        continue
                    current = decision.current
                    assert current is not None  # confirmed: one candidate
                    core.observe_decision(run, current)
                    finished = core.pre_act(run, current, ctx, should_stop)
                    if finished is not None:
                        self._emit_cycle(collector, record)
                        return finished
                    if core.reobserve_enabled(current) and not self._still_observed(
                        current, world, ctx, run, record
                    ):
                        # The world changed between observation and
                        # action: never act on a stale state, consume no
                        # budget, and restart observing at once.
                        if record is not None:
                            record.outcome = "aborted"
                        self._emit_cycle(collector, record)
                        continue
                    core.act_guard(run, current)
                    runtime = core.runtime_snapshot(
                        run, current, expected=run.cycle_expected
                    )
                    if record is None:
                        with _runtime_scope(runtime):
                            outcome = self.states[current].act(world, ctx)
                    else:
                        started = time.perf_counter()
                        try:
                            with _runtime_scope(runtime):
                                outcome = self.states[current].act(world, ctx)
                        finally:
                            record.act_ms = (time.perf_counter() - started) * 1000
                        record.outcome = _outcome_label(outcome)
                    decision = core.act_decision(run, current, outcome)
                    self._emit_cycle(collector, record)
                    if isinstance(decision, Paused):
                        if (
                            collector is not None
                            and collector.has("handoff")
                            and collector.emit("handoff", decision)
                        ):
                            core.handoff_resolved(run)
                            continue
                        return core.pause(decision)
                    if decision is not None:
                        return decision
                    sleep(poll)
                except BaseException:
                    # Anomaly, a raising action or callback, a stop
                    # check that raised: the cycle still reports,
                    # once, before the failure ends the job. An
                    # already emitted record is not repeated.
                    self._emit_cycle(collector, record)
                    raise
            raise Anomaly("max_cycles", str(max_cycles))
        except BaseException as exc:
            core.fail(exc)
            raise


def _dashboard_url(dashboard: bool | int | str | None) -> str | None:
    """Resolve ``dashboard`` to a URL, or ``None`` when watching is off.

    ``None`` and ``False`` return before the dashboard package is
    imported. Any other value imports it, and a missing extra or a
    taken port raises before the job starts.
    """
    if dashboard is None or dashboard is False:
        return None
    from expect_observe.watch import prepare_dashboard

    return prepare_dashboard(dashboard)
