"""The asynchronous machine, twin of the synchronous one."""

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from expect_observe._core import Entry
from expect_observe._loop import (
    RunSettings,
    matched_states_async,
    run_cycles_async,
)
from expect_observe.errors import Anomaly
from expect_observe.machine import MachineBase, import_dashboard
from expect_observe.state import AsyncState
from expect_observe.types import (
    Cycle,
    Mode,
    Observation,
    Paused,
    RunResult,
    StateName,
    UnknownState,
)


class AsyncMachine(MachineBase):
    """An asynchronous state machine following the observed state.

    The async twin of :class:`Machine`, for worlds whose API is
    async, such as Playwright's async page: states subclass
    :class:`AsyncState` with coroutine ``detect()`` and ``act()``,
    the pause between cycles is an awaitable ``sleep`` defaulting to
    :func:`asyncio.sleep`, and the ``on_*`` subscribers are async
    callbacks.
    Everything else is the same execution semantics, decided by the same
    core: one execution per machine, handoff pauses, ``resume()``,
    perpetual mode, guards, store, and diagrams.

    Evidence collection is sequential by design: detectors run one
    at a time, in declaration order, so every piece of evidence in
    one observation comes from the same logical instant of the
    world instead of racing page mutations.
    """

    def __init__(
        self,
        name: str,
        states: Iterable[AsyncState],
        mode: Mode = "lenient",
        store: str | Path | None = None,
        max_acts_per_state: int | None = 20,
        perpetual: bool = False,
        unknown_grace_cycles: int = 3,
        reobserve_before_act: bool = True,
        near_miss_max_missing: int = 1,
    ) -> None:
        """Create a machine from asynchronous state instances.

        Args:
            name: Machine name, used as the diagram title.
            states: Instances of :class:`AsyncState` subclasses, each
                with a unique, non-empty ``name`` class attribute.
                Sync states are refused: sync and async never mix.
            mode: ``"lenient"`` or ``"strict"`` handling of undeclared
                transitions.
            store: Optional JSON file path for observed transitions,
                as in :class:`Machine`.
            max_acts_per_state: Act budget per continuous stay, or
                ``None`` to turn it off, as in :class:`Machine`.
            perpetual: Run without needing a final state, as in
                :class:`Machine`.
            unknown_grace_cycles: Transient unknown grace, as in
                :class:`Machine`.
            reobserve_before_act: Reobserve right before acting, as
                in :class:`Machine`, on by default and overridable
                per state.
            near_miss_max_missing: Near-miss sensitivity on
                observation anomalies, as in :class:`Machine`.

        Raises:
            ValueError: If the definition cannot run as declared, as
                in :class:`Machine`, including a sync state mixed in.
        """
        super().__init__(
            name,
            states,
            AsyncState,
            mode=mode,
            store=store,
            max_acts_per_state=max_acts_per_state,
            perpetual=perpetual,
            unknown_grace_cycles=unknown_grace_cycles,
            reobserve_before_act=reobserve_before_act,
            near_miss_max_missing=near_miss_max_missing,
        )

    async def observe(
        self,
        world: Any,
        last: StateName | None = None,
        expected: StateName | Iterable[StateName] | None = None,
        ctx: Any = None,
    ) -> StateName:
        """Return the observed state, applying the uniqueness guard.

        The async twin of :meth:`Machine.observe`: the uniqueness guard
        and history tie-breaking are the shared core's decision over
        sequentially collected evidence.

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
        return self._core.decide(await self.matched(world, ctx), last, expected)

    async def matched(self, world: Any, ctx: Any = None) -> list[StateName]:
        """Return every state whose ``detect()`` matches the world.

        Detectors are awaited sequentially, in declaration order, so
        the evidence comes from one logical instant. A state whose
        ``detect()`` raises is treated as not matching. Named
        evidence is kept in :attr:`evidence` for inspection.

        Args:
            world: The observed object passed to each ``detect()``.
                The framework calls no method on it.
            ctx: Context passed to Mealy detectors, ``detect(world,
                ctx)``. Moore detectors receive only the world.

        Returns:
            Matching state names, in the order states were given.
        """
        return await matched_states_async(self._core, world, ctx)

    def on_observe(
        self,
        callback: Callable[[Observation], Awaitable[object]],
        suppress: bool = True,
    ) -> Callable[[], None]:
        """Subscribe to every observation, as in :meth:`Machine.on_observe`.

        The callback is awaited. All subscribers of an event run
        concurrently with :func:`asyncio.gather`; only the failures
        of those with ``suppress=False`` stop the run.

        Args:
            callback: Async callable awaited with each
                :class:`Observation`.
            suppress: As in :meth:`Machine.on_observe`.

        Returns:
            The function that unsubscribes this callback.
        """
        return self._events.observe.add(callback, suppress)

    def on_cycle(
        self,
        callback: Callable[[Cycle], Awaitable[object]],
        suppress: bool = True,
    ) -> Callable[[], None]:
        """Subscribe to every finished turn, as in :meth:`Machine.on_cycle`.

        Awaited and ordered as in :meth:`on_observe`.

        Args:
            callback: Async callable awaited with each :class:`Cycle`.
            suppress: As in :meth:`Machine.on_observe`.

        Returns:
            The function that unsubscribes this callback.
        """
        return self._events.cycle.add(callback, suppress)

    def on_unknown(
        self,
        callback: Callable[[UnknownState], Awaitable[object]],
        suppress: bool = True,
    ) -> Callable[[], None]:
        """Subscribe to unknown episodes, as in :meth:`Machine.on_unknown`.

        Awaited and ordered as in :meth:`on_observe`.

        Args:
            callback: Async callable awaited with each
                :class:`UnknownState`.
            suppress: As in :meth:`Machine.on_observe`.

        Returns:
            The function that unsubscribes this callback.
        """
        return self._events.unknown.add(callback, suppress)

    def on_anomaly(
        self,
        callback: Callable[[Anomaly], Awaitable[object]],
        suppress: bool = True,
    ) -> Callable[[], None]:
        """Subscribe to anomalies, as in :meth:`Machine.on_anomaly`.

        Awaited and ordered as in :meth:`on_observe`.

        Args:
            callback: Async callable awaited with each :class:`Anomaly`.
            suppress: As in :meth:`Machine.on_anomaly`.

        Returns:
            The function that unsubscribes this callback.
        """
        return self._events.anomaly.add(callback, suppress)

    def on_handoff(
        self,
        callback: Callable[[Paused], Awaitable[object]],
        suppress: bool = True,
    ) -> Callable[[], None]:
        """Subscribe to handoff pauses, as in :meth:`Machine.on_handoff`.

        Awaited and ordered as in :meth:`on_observe`. The pause is
        resolved when any subscriber returns true.

        Args:
            callback: Async callable awaited with each :class:`Paused`.
            suppress: As in :meth:`Machine.on_handoff`.

        Returns:
            The function that unsubscribes this callback.
        """
        return self._events.handoff.add(callback, suppress)

    async def run(
        self,
        world: Any,
        ctx: Any,
        poll: float = 3.0,
        max_cycles: int | None = 1000,
        should_stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        dashboard: bool | str = False,
    ) -> RunResult:
        """Run cycles until a final state, ``Done``, a stop, or an anomaly.

        The async twin of :meth:`Machine.run`, with the same execution
        semantics: one execution per machine, a second call raises
        :class:`MachineAlreadyRan` even while paused, handoff states
        pause with a declared need, and perpetual mode rests until
        stopped. Only the loop differs: evidence, actions, the
        subscribers, and sleeping are awaited.

        Args:
            world: The observed object passed to ``detect()`` and
                ``act()``. The framework calls no method on it.
            ctx: Context shared with detectors and actions, of any
                type, as in :meth:`Machine.run`.
            poll: Seconds to pause between cycles, handed to
                ``sleep``.
            max_cycles: Hard cap on cycles before an anomaly. ``None``
                turns the cap off.
            should_stop: Optional callable checked after each
                observation. Returning true ends the execution cleanly.
            sleep: Awaitable pause callback called with ``poll``
                seconds between cycles. The default is
                :func:`asyncio.sleep`. Pass a world-specific pause
                when waiting must pump that world's event loop.
            dashboard: As in :meth:`Machine.run`. The reporter is
                the async one, and its queue is closed with
                ``await`` when the call ends, anomaly included.

        Returns:
            :class:`Finished` with the ending state, or
            :class:`Paused` with the handoff state and its declared
            need when the execution paused there.

        Raises:
            MachineAlreadyRan: If this machine already ran, including
                while paused at a handoff, unless :meth:`next` stopped
                it between steps.
            Anomaly: As in :meth:`Machine.run`.
            CallbackFailed: As in :meth:`Machine.run`.
            DashboardNotInstalled: As in :meth:`Machine.run`. The
                run does not start.
            DashboardUnreachable: As in :meth:`Machine.run`. The
                run does not start.
            ValueError: If ``max_cycles`` is not positive, ``poll``
                is negative, or ``dashboard`` is a URL that is not
                http or https.
            TypeError: If ``dashboard`` is not ``True``, ``False``, or a URL.
        """
        result = await self._execute(
            "run",
            world,
            ctx,
            dashboard,
            RunSettings(
                poll=poll,
                max_cycles=max_cycles,
                should_stop=should_stop,
                sleep=sleep,
            ),
        )
        assert result is not None  # only next() stops between steps
        return result

    async def resume(
        self,
        world: Any,
        ctx: Any,
        poll: float = 3.0,
        max_cycles: int | None = 1000,
        should_stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        dashboard: bool | str = False,
    ) -> RunResult:
        """Continue an execution paused at a handoff state.

        The async twin of :meth:`Machine.resume`: the same execution
        continues on the same state instances, the first observation
        rediscovers the current state, a change since the pause is
        recorded from the handoff state, and the act budget and
        timeout clock start fresh.

        Args:
            world: The observed object, as in :meth:`run`.
            ctx: Context shared with detectors and actions, usually
                updated with the human input.
            poll: Seconds to pause between cycles, handed to
                ``sleep``.
            max_cycles: Hard cap on cycles in this resumed stretch.
                ``None`` turns the cap off.
            should_stop: Optional callable checked after each
                observation. Returning true ends the execution cleanly and
                forfeits any later resume.
            sleep: Awaitable pause callback, as in :meth:`run`.
            dashboard: As in :meth:`run`, including the reused
                ``run_id`` and a reporter closed when the call ends.

        Returns:
            :class:`Finished` with the ending state, or
            :class:`Paused` when the execution pauses at the next handoff.

        Raises:
            ResumeNotAllowed: If the execution is not paused at a handoff.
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
        result = await self._execute(
            "resume",
            world,
            ctx,
            dashboard,
            RunSettings(
                poll=poll,
                max_cycles=max_cycles,
                should_stop=should_stop,
                sleep=sleep,
            ),
        )
        assert result is not None  # only next() stops between steps
        return result

    async def next(
        self,
        world: Any,
        ctx: Any,
        poll: float = 3.0,
        max_cycles: int | None = 1000,
        should_stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        dashboard: bool | str = False,
        every_observation: bool = False,
    ) -> RunResult | None:
        """Run the execution one step: up to the next action, not into it.

        The async twin of :meth:`Machine.next`: each call finishes
        what the previous one left, then observes until a state is
        confirmed and stops right before its ``act()``, or after
        every observation with ``every_observation``.

        Args:
            world: The observed object, as in :meth:`run`.
            ctx: Context shared with detectors and actions.
            poll: Seconds to pause between cycles inside this call.
            max_cycles: Hard cap on cycles in this stretch, counted
                across steps. ``None`` turns the cap off.
            should_stop: Optional callable checked after each
                confirmed observation.
            sleep: Awaitable pause callback, as in :meth:`run`.
            dashboard: As in :meth:`run`, with a reporter for this
                call only.
            every_observation: Stop after every observation, not only
                before an action.

        Returns:
            ``None`` when the call stopped between steps, or
            :class:`Finished` or :class:`Paused` when the execution
            ended or paused.

        Raises:
            MachineAlreadyRan: If the execution is over.
            Anomaly: As in :meth:`Machine.run`.
            CallbackFailed: As in :meth:`Machine.run`.
            DashboardNotInstalled: As in :meth:`Machine.run`.
            DashboardUnreachable: As in :meth:`Machine.run`.
            ValueError: As in :meth:`Machine.run`.
            TypeError: As in :meth:`Machine.run`.
        """
        return await self._execute(
            "next",
            world,
            ctx,
            dashboard,
            RunSettings(
                poll=poll,
                max_cycles=max_cycles,
                should_stop=should_stop,
                sleep=sleep,
                step=True,
                every_observation=every_observation,
            ),
        )

    async def _execute(
        self,
        entry: Entry,
        world: Any,
        ctx: Any,
        dashboard: bool | str,
        settings: RunSettings,
    ) -> RunResult | None:
        """Async twin of :meth:`Machine._execute`."""
        if not isinstance(dashboard, bool | str):
            raise TypeError("dashboard must be True, False, or an http(s) URL")
        if dashboard is not False:
            watch = import_dashboard()
            url = await asyncio.to_thread(watch.resolve_url, dashboard)
            if self._dashboard_execution is None:
                self._dashboard_execution = watch.DashboardExecution()
            watching = watch.watch_async(self._dashboard_execution, self, url)
        else:
            watching = nullcontext()

        run = self._core.begin(entry, settings.poll, settings.max_cycles)

        async with watching:
            return await run_cycles_async(
                self._core, self._events, world, ctx, run, settings
            )
