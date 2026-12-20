"""The synchronous machine and the surface both machines share."""

import time
from collections.abc import Callable, Iterable
from contextlib import nullcontext
from pathlib import Path
from types import ModuleType
from typing import Any, Self

import expect_observe._loop as loop
from expect_observe._core import Core, Entry
from expect_observe._events import Events
from expect_observe.errors import Anomaly, DashboardNotInstalled
from expect_observe.state import State, StateDefinition
from expect_observe.types import (
    Cycle,
    MachineSnapshot,
    Mode,
    Observation,
    ObservedEntry,
    ObservedEvidence,
    Paused,
    RunResult,
    StateName,
    UnknownState,
)


class MachineBase:
    """Shared surface of both machines, delegating to the core.

    Attributes:
        name: Machine name, used as the diagram title.
        mode: ``"lenient"`` records undeclared transitions as dynamic;
            ``"strict"`` raises an anomaly for them.
        states: State instances by name, in the order given.
        store: Optional path of the JSON file holding observed
            transitions between executions.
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
        states: Iterable[StateDefinition],
        state_type: type[StateDefinition],
        mode: Mode = "lenient",
        store: str | Path | None = None,
        max_acts_per_state: int | None = 20,
        perpetual: bool = False,
        unknown_grace_cycles: int = 3,
        reobserve_before_act: bool = True,
        near_miss_max_missing: int = 1,
    ) -> None:
        """Create the machine over a fresh decision core."""
        self._core = Core(
            name,
            states,
            state_type,
            mode=mode,
            store=store,
            max_acts_per_state=max_acts_per_state,
            perpetual=perpetual,
            unknown_grace_cycles=unknown_grace_cycles,
            reobserve_before_act=reobserve_before_act,
            near_miss_max_missing=near_miss_max_missing,
        )
        self._events = Events()
        self._dashboard_execution: Any = None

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

    @property
    def evidence(self) -> ObservedEvidence:
        """Named detector evidence from the most recent observation."""
        return self._core.evidence

    @property
    def observed(self) -> dict[tuple[StateName, StateName], ObservedEntry]:
        """Recorded transitions keyed by ``(source, target)``."""
        return self._core.observed

    @property
    def run_id(self) -> str | None:
        """Identity of this execution on a dashboard, if watching was turned on.

        Generated the first time ``run()`` or ``resume()`` is called
        with ``dashboard`` set, then reused for the rest of the execution,
        including ``resume()``. ``None`` while watching is off.
        """
        return (
            None
            if self._dashboard_execution is None
            else self._dashboard_execution.run_id
        )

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


class Machine(MachineBase):
    """A synchronous state machine following the observed state.

    Build it from :class:`State` instances, typically in a builder
    function that returns a fresh machine per execution, then call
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
                executions learned.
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
            perpetual: Run without needing a final state. The execution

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
            mode=mode,
            store=store,
            max_acts_per_state=max_acts_per_state,
            perpetual=perpetual,
            unknown_grace_cycles=unknown_grace_cycles,
            reobserve_before_act=reobserve_before_act,
            near_miss_max_missing=near_miss_max_missing,
        )

    def observe(
        self,
        world: Any,
        last: StateName | None = None,
        expected: StateName | Iterable[StateName] | None = None,
        ctx: Any = None,
    ) -> StateName:
        """Return the observed state, applying the uniqueness guard.

        Exactly one candidate confirms itself as the observed state.
        With several matches, history breaks the tie: matching states
        reachable from ``last`` by a declared or observed transition,
        or equal to ``last``, are kept; a single expected destination wins among
        them, and a single survivor becomes the observed state. The
        expectation only guides tie-breaking: the observed state is
        what detection confirms in the world.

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
        return self._core.decide(self.matched(world, ctx), last, expected)

    def matched(self, world: Any, ctx: Any = None) -> list[StateName]:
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
        return loop.matched_states(self._core, world, ctx)

    def on_observe(
        self, callback: Callable[[Observation], object], suppress: bool = True
    ) -> Callable[[], None]:
        """Subscribe to every observation, reported before ``act()`` runs.

        The callback gets the frozen :class:`Observation` once the
        evidence is decided, so a watcher shows the current state, or
        the lack of one, without waiting for the cycle to finish.
        Every turn reports: the surviving candidates say which, none
        for unknown, one for the confirmed state, several still tied
        for ambiguous, with evidence and near misses attached either
        way. It fires for final and stopped cycles too, before
        reobservation, and before an anomaly the turn earned is
        raised. Without a subscriber nothing is copied or built.

        Subscribers are called in registration order, and stay
        subscribed across ``run()`` and ``resume()`` until removed.

        Args:
            callback: Called with each :class:`Observation`.
            suppress: Whether an exception from ``callback`` is logged
                on the ``expect_observe`` logger and ignored. With
                ``False`` it stops the run before the action, after
                the other subscribers ran, as :class:`CallbackFailed`.

        Returns:
            The function that unsubscribes this callback.
        """
        return self._events.observe.add(callback, suppress)

    def on_cycle(
        self, callback: Callable[[Cycle], object], suppress: bool = True
    ) -> Callable[[], None]:
        """Subscribe to every finished turn of the loop.

        The callback gets the frozen :class:`Cycle` record: observed
        state, matched states, evidence, expectation, outcome,
        detector times and error type names, and action time. It
        fires once on every way out of a cycle, unknown, aborted
        reobservation, final, paused, and anomaly included, before
        the unknown, anomaly, and handoff events and the pause between
        cycles. Writing a journal from it is the caller's job; the
        library opens no file. Without a subscriber nothing is timed,
        copied, or built. Cycle numbering restarts in each
        ``resume()`` stretch.

        Args:
            callback: Called with each :class:`Cycle`.
            suppress: As in :meth:`on_observe`. A failed cycle is
                never reported again.

        Returns:
            The function that unsubscribes this callback.
        """
        return self._events.cycle.add(callback, suppress)

    def on_unknown(
        self, callback: Callable[[UnknownState], object], suppress: bool = True
    ) -> Callable[[], None]:
        """Subscribe to unknown episodes, on their first cycle.

        The callback gets the :class:`UnknownState` declaration once per
        episode. Without a subscriber the episode warns on the
        ``expect_observe`` logger. Either way the execution rides
        through up to ``unknown_grace_cycles`` unknown cycles before
        the ``unknown`` anomaly.

        Args:
            callback: Called with each :class:`UnknownState`.
            suppress: As in :meth:`on_observe`.

        Returns:
            The function that unsubscribes this callback.
        """
        return self._events.unknown.add(callback, suppress)

    def on_anomaly(
        self, callback: Callable[[Anomaly], object], suppress: bool = True
    ) -> Callable[[], None]:
        """Subscribe to anomalies, called before the anomaly is raised.

        For example, to capture a screenshot for debugging. The
        anomaly still ends the run.

        Args:
            callback: Called with each :class:`Anomaly`.
            suppress: As in :meth:`on_observe`. A strict subscriber
                that raises ends the run with :class:`CallbackFailed`
                instead of the anomaly.

        Returns:
            The function that unsubscribes this callback.
        """
        return self._events.anomaly.add(callback, suppress)

    def on_handoff(
        self, callback: Callable[[Paused], object], suppress: bool = True
    ) -> Callable[[], None]:
        """Subscribe to handoff pauses, to resolve them inside the call.

        The callback gets the :class:`Paused` declaration and owns the
        channel and the wait: message the human, block, poll, then put
        the answer where the states read it, usually ``ctx``, and
        return true to continue the execution inside the same
        ``run()`` or ``resume()``, with the act budget and timeout
        clock fresh and the state rediscovered by observation. The
        pause is resolved when any subscriber returns true. Otherwise,
        or without a subscriber, the call returns :class:`Paused` and
        :meth:`resume` continues later.

        Args:
            callback: Called with each :class:`Paused`.
            suppress: As in :meth:`on_observe`. A suppressed failure
                counts as not resolving the pause.

        Returns:
            The function that unsubscribes this callback.
        """
        return self._events.handoff.add(callback, suppress)

    def run(
        self,
        world: Any,
        ctx: Any,
        poll: float = 3.0,
        max_cycles: int | None = 1000,
        should_stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        dashboard: bool | str = False,
    ) -> RunResult:
        """Run cycles until a final state, ``Done``, a stop, or an anomaly.

        A machine carries one execution: the execution is spent the moment this
        method starts, even when it ends in an anomaly, and a second
        call raises :class:`MachineAlreadyRan`, including while the
        execution is paused at a handoff. Build a fresh machine for another
        execution, typically by calling the builder again. The pause inside
        the execution continues through :meth:`resume`. The one
        exception is an execution stopped between steps by
        :meth:`next`: this method continues it at full speed.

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
        destination. ``Done`` ends the execution, except in a
        ``handoff`` state, where it pauses the execution: the machine
        declares the pause and the state's ``need``, and the caller
        decides the channel and the wait. Without an
        :meth:`on_handoff` subscriber the call returns :class:`Paused`
        and :meth:`resume` continues later. With one, the subscriber
        resolves the pause inside this call. The machine knows no
        channel and no human time.

        Callbacks are not arguments: subscribe them on the machine
        with :meth:`on_observe`, :meth:`on_cycle`, :meth:`on_unknown`,
        :meth:`on_anomaly`, and :meth:`on_handoff`, before this call
        or between stretches.

        A perpetual machine needs no final state: it cycles and rests
        until the caller stops it, still within this single execution, with
        handoff pauses resumed the same way. The stop is checked
        after each observation, before ``act()``, so a stopped execution
        returns :class:`Finished` in the last observed state and
        never acts on the way out. Anomalies raise in perpetual mode
        exactly as in a finite execution.

        Args:
            world: The observed object passed to ``detect()`` and
                ``act()``. The framework calls no method on it: a
                browser page, a robot handle, a file, or an API
                client are all equally fine.
            ctx: Context shared with detectors and actions, of any
                type. The machine never reads or writes it.
            poll: Seconds to pause between cycles, handed to
                ``sleep``.
            max_cycles: Hard cap on cycles before an anomaly. ``None``
                turns the cap off, for a perpetual execution bounded by
                ``should_stop`` instead.
            should_stop: Optional callable checked after each
                observation. Returning true ends the execution cleanly.
                This is the normal way to stop a perpetual machine,
                for example from a signal handler flag or a queue
                shutdown.
            sleep: Pause callback called with ``poll`` seconds
                between cycles. The default is :func:`time.sleep`.
                Pass a world-specific pause when waiting must pump
                that world's event loop, for example a browser
                page's own timed wait. The framework itself knows
                no page API.
            dashboard: Where to show this run: ``True``, ``False``, or
                a URL. ``False``, the default, leaves watching off:
                the dashboard package is not imported and the run
                pays nothing for it. The run
                never starts a dashboard, it reports to one that is
                already running, for example from
                ``python -m expect_observe_dashboard``. ``True`` is
                the default local URL, ``http://127.0.0.1:8765``,
                and an http(s) URL names another dashboard. Its
                ``/healthz`` is asked before the machine moves: when
                no dashboard answers,
                :class:`DashboardUnreachable` is raised and the run
                does not start. A dashboard that dies mid-run only
                loses the later records.
                Several executions may report to that same host.
                The server separates them
                by ``run_id``. The declared snapshot is sent
                automatically. The dashboard subscribes to
                :meth:`on_observe` and :meth:`on_cycle` after the
                caller's subscribers, for this call only. The
                ``run_id`` is generated the first time watching is
                on, stored on the machine, and reused by
                :meth:`resume`. Each call builds its own reporter
                and closes it when the call ends, including an
                anomaly or any other exception, flushing with a
                short timeout. If the dashboard extra is
                not installed, :class:`DashboardNotInstalled` is
                raised and the run does not start.

        Returns:
            :class:`Finished` with the ending state, or
            :class:`Paused` with the handoff state and its declared
            need when the execution paused there.

        Raises:
            MachineAlreadyRan: If this machine already ran, including
                while paused at a handoff, unless :meth:`next` stopped
                it between steps.
            Anomaly: On unknown observation past the grace cycles,
                ambiguous observation, state timeout,
                act budget exhaustion, an undeclared transition in
                strict mode, or exceeding ``max_cycles``.
            CallbackFailed: If a subscriber registered with
                ``suppress=False`` raised. The other subscribers of
                that event ran first.
            DashboardNotInstalled: If ``dashboard`` is set and the
                extra is not installed. The run does not start.
            DashboardUnreachable: If no dashboard answers at the
                ``dashboard`` target. The run does not start.
            ValueError: If ``max_cycles`` is not positive, ``poll``
                is negative, or ``dashboard`` is a URL that is not
                http or https.
            TypeError: If ``dashboard`` is not ``True``, ``False``, or a URL.
        """
        result = self._execute(
            "run",
            world,
            ctx,
            dashboard,
            loop.RunSettings(
                poll=poll,
                max_cycles=max_cycles,
                should_stop=should_stop,
                sleep=sleep,
            ),
        )
        assert result is not None  # only next() stops between steps
        return result

    def resume(
        self,
        world: Any,
        ctx: Any,
        poll: float = 3.0,
        max_cycles: int | None = 1000,
        should_stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        dashboard: bool | str = False,
    ) -> RunResult:
        """Continue an execution paused at a handoff state.

        A handoff is a pause, not an ending: when a ``handoff``
        state's ``act()`` returns ``Done()``, the call returns
        :class:`Paused` declaring the state and its ``need``, and
        the caller does whatever the human step needs, such as
        collecting a code into ``ctx``, through whatever channel and
        wait it chooses. ``resume()`` then continues the same execution on
        the same state instances, so what ``self`` carries survives
        the pause. Several handoffs in one execution are fine: each pause
        takes its own ``resume()``, or an :meth:`on_handoff`
        subscriber resolves it inside the call. Subscribers stay on
        the machine across the pause.

        The first observation rediscovers the current state from the
        world instead of assuming the handoff state still holds, and
        a change since the pause is recorded as an observed
        transition from the handoff state, store included. The act
        budget and the state timeout clock start fresh, so time
        spent waiting on the human never counts against the execution.

        Args:
            world: The observed object, as in :meth:`run`. It may be
                the same object or a fresh handle on the same world.
            ctx: Context shared with detectors and actions, usually
                the run context updated with the human input.
            poll: Seconds to pause between cycles, handed to
                ``sleep``.
            max_cycles: Hard cap on cycles in this resumed stretch.
                ``None`` turns the cap off.
            should_stop: Optional callable checked after each
                observation. Returning true ends the execution cleanly and
                forfeits any later resume.
            sleep: Pause callback called with ``poll`` seconds
                between cycles, as in :meth:`run`.
            dashboard: As in :meth:`run`. The ``run_id`` generated
                on the first watched stretch is reused, so this
                pause and the continuation are one execution. This
                stretch gets its own reporter, closed when the call
                ends.

        Returns:
            :class:`Finished` with the ending state, or
            :class:`Paused` when the execution pauses at the next handoff.

        Raises:
            ResumeNotAllowed: If the execution is not paused at a handoff:
                it never ran, ended at a final state or ``Done``
                outside a handoff, raised an anomaly, was stopped, or
                is stopped between steps by :meth:`next`.
            Anomaly: As in :meth:`run`.
            CallbackFailed: As in :meth:`run`.
            DashboardNotInstalled: As in :meth:`run`. The pause
                survives a missing extra.
            DashboardUnreachable: As in :meth:`run`. The pause
                survives a missing dashboard.
            ValueError: If ``max_cycles`` is not positive, ``poll``
                is negative, or ``dashboard`` is a URL that is not
                http or https.
                The pause survives a rejected argument.
            TypeError: If ``dashboard`` is not ``True``, ``False``, or a URL. The
                pause survives a rejected argument.
        """
        result = self._execute(
            "resume",
            world,
            ctx,
            dashboard,
            loop.RunSettings(
                poll=poll,
                max_cycles=max_cycles,
                should_stop=should_stop,
                sleep=sleep,
            ),
        )
        assert result is not None  # only next() stops between steps
        return result

    def next(
        self,
        world: Any,
        ctx: Any,
        poll: float = 3.0,
        max_cycles: int | None = 1000,
        should_stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        dashboard: bool | str = False,
        every_observation: bool = False,
    ) -> RunResult | None:
        """Run the execution one step: up to the next action, not into it.

        For debugging: each call finishes what the previous one left,
        usually the action of the state it stopped in, then observes
        until a state is confirmed and stops right before its
        ``act()``. The moment the next action runs is yours. The
        first call starts the execution and only observes.

        A call keeps observing through unknown cycles, resting
        ``poll`` seconds between them as :meth:`run` does, until a
        state is confirmed. With ``every_observation`` it stops after
        every observation instead, unknown and anomalous ones
        included: an anomaly the observation earned then raises at
        the start of the following call.

        It is the same execution as :meth:`run`: a confirmed final
        state, a stop, or ``Done`` end it, a handoff pauses it, and
        an anomaly ends it, all as in :meth:`run`. Steps mix with the
        other calls: :meth:`run` continues a stepped execution at
        full speed, and a handoff pause continues through
        :meth:`resume` or through ``next()`` itself. Subscribers are
        notified as in :meth:`run`; the cycle record of a step is
        emitted when its action finished, in the following call.

        Args:
            world: The observed object, as in :meth:`run`. It may be
                changed between calls: the reobservation before the
                action, unless turned off, catches a world that left
                the state the call stopped in.
            ctx: Context shared with detectors and actions, as in
                :meth:`run`.
            poll: Seconds to pause between cycles inside this call,
                handed to ``sleep``: after the action, and between
                unknown observations.
            max_cycles: Hard cap on cycles in this stretch of the
                execution, counted across steps. ``None`` turns the
                cap off.
            should_stop: Optional callable checked after each
                confirmed observation, as in :meth:`run`.
            sleep: Pause callback called with ``poll`` seconds, as in
                :meth:`run`.
            dashboard: As in :meth:`run`, with a reporter for this
                call only.
            every_observation: Stop after every observation, not only
                before an action.

        Returns:
            ``None`` when the call stopped between steps, or
            :class:`Finished` or :class:`Paused`, as in :meth:`run`,
            when the execution ended or paused.

        Raises:
            MachineAlreadyRan: If the execution is over, ended by
                :meth:`run` or by an earlier step.
            Anomaly: As in :meth:`run`.
            CallbackFailed: As in :meth:`run`.
            DashboardNotInstalled: As in :meth:`run`.
            DashboardUnreachable: As in :meth:`run`.
            ValueError: As in :meth:`run`. A step survives a rejected
                argument.
            TypeError: As in :meth:`run`.
        """
        return self._execute(
            "next",
            world,
            ctx,
            dashboard,
            loop.RunSettings(
                poll=poll,
                max_cycles=max_cycles,
                should_stop=should_stop,
                sleep=sleep,
                step=True,
                every_observation=every_observation,
            ),
        )

    def _execute(
        self,
        entry: Entry,
        world: Any,
        ctx: Any,
        dashboard: bool | str,
        settings: loop.RunSettings,
    ) -> RunResult | None:
        """Start or continue the execution, then run it, watched if asked.

        The dashboard argument is resolved before the execution starts, so
        a rejected argument, a missing extra, or a missing dashboard leaves
        the execution unspent and a pause intact.
        """
        if not isinstance(dashboard, bool | str):
            raise TypeError("dashboard must be True, False, or an http(s) URL")
        if dashboard is not False:
            watch = import_dashboard()
            url = watch.resolve_url(dashboard)
            if self._dashboard_execution is None:
                self._dashboard_execution = watch.DashboardExecution()
            watching = watch.watch_sync(self._dashboard_execution, self, url)
        else:
            watching = nullcontext()

        run = self._core.begin(entry, settings.poll, settings.max_cycles)

        with watching:
            return loop.run_cycles(self._core, self._events, world, ctx, run, settings)


def import_dashboard() -> ModuleType:
    """The dashboard's run wiring, imported only when a run asks for it.

    Raises:
        DashboardNotInstalled: If the extra is not installed. The run
            does not start.
    """
    try:
        from expect_observe_dashboard import watch
    except ImportError as exc:
        raise DashboardNotInstalled() from exc
    return watch
