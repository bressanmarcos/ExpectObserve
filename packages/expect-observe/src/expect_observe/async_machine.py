"""The asynchronous machine, twin of the synchronous one."""

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any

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
    :func:`asyncio.sleep`, and ``on_handoff`` is an async callback.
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

    async def run(
        self,
        world: Any,
        ctx: Any,
        poll: float = 3.0,
        on_anomaly: Callable[[Anomaly], None] | None = None,
        max_cycles: int | None = 1000,
        should_stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        on_handoff: Callable[[Paused], Awaitable[bool]] | None = None,
        on_unknown: Callable[[UnknownState], Awaitable[None]] | None = None,
        on_cycle: Callable[[Cycle], Awaitable[None]] | None = None,
        on_observe: Callable[[Observation], Awaitable[None]] | None = None,
        dashboard: bool | str = False,
    ) -> RunResult:
        """Run cycles until a final state, ``Done``, a stop, or an anomaly.

        The async twin of :meth:`Machine.run`, with the same execution
        semantics: one execution per machine, a second call raises
        :class:`MachineAlreadyRan` even while paused, handoff states
        pause with a declared need, and perpetual mode rests until
        stopped. Only the loop differs: evidence, actions, the
        handoff callback, and sleeping are awaited.

        Args:
            world: The observed object passed to ``detect()`` and
                ``act()``. The framework calls no method on it.
            ctx: Context shared with detectors and actions, including
                the stop signal keys and attributes of
                :meth:`Machine.run`.
            poll: Seconds to pause between cycles, handed to
                ``sleep``.
            on_anomaly: Optional callback invoked with each observation
                anomaly before it is re-raised.
            max_cycles: Hard cap on cycles before an anomaly. ``None``
                turns the cap off.
            should_stop: Optional callable checked after each
                observation. Returning true ends the execution cleanly.
            sleep: Awaitable pause callback called with ``poll``
                seconds between cycles. The default is
                :func:`asyncio.sleep`. Pass a world-specific pause
                when waiting must pump that world's event loop.
            on_handoff: Optional async callback invoked with the
                :class:`Paused` declaration when a handoff state
                pauses the execution. It owns the channel and the wait and
                returns true to continue inside this call, or false
                to stay paused for :meth:`resume`. Without a callback
                every handoff pause returns :class:`Paused` at once.
            on_unknown: Optional async callback invoked once per
                unknown episode, on its first cycle, as in
                :meth:`Machine.run`. Without it the episode warns on
                the ``expect_observe`` logger.
            on_cycle: Optional async callback invoked once per cycle
                with the frozen :class:`Cycle` record, awaited like
                ``on_unknown`` and ``on_handoff``, on every way out
                of a cycle and before the other callbacks, as in
                :meth:`Machine.run`. Without it nothing is timed,
                copied, or built. A callback that raises ends the
                run and is never retried.
            on_observe: Optional async callback invoked once per
                observation with the frozen :class:`Observation`,
                awaited after the evidence is decided and before
                ``act()`` runs, as in :meth:`Machine.run`. Every
                turn reports, unknown and ambiguous included,
                with the surviving candidates saying which.
                Without it nothing is copied or built; a callback
                that raises ends the run before the action.
            dashboard: As in :meth:`Machine.run`. The reporter is
                the async one, and its queue is closed with
                ``await`` when the call ends, anomaly included. The
                local server, when this call starts one, is the same
                threaded server a sync machine would start. No
                browser is opened.

        Returns:
            :class:`Finished` with the ending state, or
            :class:`Paused` with the handoff state and its declared
            need when the execution paused there.

        Raises:
            MachineAlreadyRan: If this machine already ran, including
                while paused at a handoff.
            Anomaly: As in :meth:`Machine.run`.
            DashboardNotInstalled: As in :meth:`Machine.run`. The
                run does not start.
            DashboardUnreachable: As in :meth:`Machine.run`. The
                run does not start.
            ValueError: If ``max_cycles`` is not positive, ``poll``
                is negative, or ``dashboard`` is a URL that is not
                http or https.
            TypeError: If ``dashboard`` is not ``True``, ``False``, or a URL.
        """
        return await self._execute(
            False,
            world,
            ctx,
            dashboard,
            RunSettings(
                poll=poll,
                on_anomaly=on_anomaly,
                max_cycles=max_cycles,
                should_stop=should_stop,
                sleep=sleep,
                on_handoff=on_handoff,
                on_unknown=on_unknown,
                on_cycle=on_cycle,
                on_observe=on_observe,
            ),
        )

    async def resume(
        self,
        world: Any,
        ctx: Any,
        poll: float = 3.0,
        on_anomaly: Callable[[Anomaly], None] | None = None,
        max_cycles: int | None = 1000,
        should_stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        on_handoff: Callable[[Paused], Awaitable[bool]] | None = None,
        on_unknown: Callable[[UnknownState], Awaitable[None]] | None = None,
        on_cycle: Callable[[Cycle], Awaitable[None]] | None = None,
        on_observe: Callable[[Observation], Awaitable[None]] | None = None,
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
            on_anomaly: Optional callback invoked with each observation
                anomaly before it is re-raised.
            max_cycles: Hard cap on cycles in this resumed stretch.
                ``None`` turns the cap off.
            should_stop: Optional callable checked after each
                observation. Returning true ends the execution cleanly and
                forfeits any later resume.
            sleep: Awaitable pause callback, as in :meth:`run`.
            on_handoff: Optional async callback resolving a further
                handoff pause inside this call, as in :meth:`run`.
            on_unknown: Optional async unknown-episode callback, as
                in :meth:`run`.
            on_cycle: Optional async per-cycle callback, as in
                :meth:`run`. Cycle numbering restarts in this
                stretch.
            on_observe: Optional async per-observation callback,
                as in :meth:`run`. Cycle numbering restarts in
                this stretch.
            dashboard: As in :meth:`run`, including the reused
                ``run_id`` and a reporter closed when the call ends.

        Returns:
            :class:`Finished` with the ending state, or
            :class:`Paused` when the execution pauses at the next handoff.

        Raises:
            ResumeNotAllowed: If the execution is not paused at a handoff.
            Anomaly: As in :meth:`run`.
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
        return await self._execute(
            True,
            world,
            ctx,
            dashboard,
            RunSettings(
                poll=poll,
                on_anomaly=on_anomaly,
                max_cycles=max_cycles,
                should_stop=should_stop,
                sleep=sleep,
                on_handoff=on_handoff,
                on_unknown=on_unknown,
                on_cycle=on_cycle,
                on_observe=on_observe,
            ),
        )

    async def _execute(
        self,
        resuming: bool,
        world: Any,
        ctx: Any,
        dashboard: bool | str,
        settings: RunSettings,
    ) -> RunResult:
        """Async twin of :meth:`Machine._execute`."""
        if not isinstance(dashboard, bool | str):
            raise TypeError("dashboard must be True, False, or an http(s) URL")
        if dashboard is not False:
            watch = import_dashboard()
            url = await asyncio.to_thread(watch.resolve_url, dashboard)
            if self._dashboard_execution is None:
                self._dashboard_execution = watch.DashboardExecution()
            watching = watch.watch_async(
                self._dashboard_execution,
                self.snapshot,
                url,
                settings.on_observe,
                settings.on_cycle,
            )
        else:
            watching = nullcontext((settings.on_observe, settings.on_cycle))

        run = self._core.begin(resuming, settings.poll, settings.max_cycles)

        async with watching as (on_observe, on_cycle):
            settings = replace(settings, on_observe=on_observe, on_cycle=on_cycle)
            return await run_cycles_async(self._core, world, ctx, run, settings)
