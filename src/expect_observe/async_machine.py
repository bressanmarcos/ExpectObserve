"""The asynchronous machine, twin of the synchronous one."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path
from typing import Any, cast

from expect_observe.core import _RunState
from expect_observe.errors import Anomaly
from expect_observe.machine import _MachineBase
from expect_observe.runtime import Runtime, _runtime_scope
from expect_observe.state import AsyncState, _detect_arity
from expect_observe.types import Detection, Mode, Paused, RunResult, UnknownState

logger = logging.getLogger("expect_observe")


class AsyncMachine(_MachineBase):
    """An asynchronous state machine following the observed state.

    The async twin of :class:`Machine`, for worlds whose API is
    async, such as Playwright's async page: states subclass
    :class:`AsyncState` with coroutine ``detect()`` and ``act()``,
    the pause between cycles is an awaitable ``sleep`` defaulting to
    :func:`asyncio.sleep`, and ``on_handoff`` is an async callback.
    Everything else is the same job semantics, decided by the same
    core: one job per machine, handoff pauses, ``resume()``,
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

        Raises:
            ValueError: If the definition cannot run as declared, as
                in :class:`Machine`, including a sync state mixed in.
        """
        super().__init__(
            name,
            states,
            AsyncState,
            "AsyncState",
            mode=mode,
            store=store,
            max_acts_per_state=max_acts_per_state,
            perpetual=perpetual,
            unknown_grace_cycles=unknown_grace_cycles,
            reobserve_before_act=reobserve_before_act,
        )

    async def candidates(self, world: Any, ctx: Any = None) -> list[str]:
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
        collected: dict[str, Detection | None] = {}
        for name, state in self.states.items():
            collected[name] = await self._detect_one(state, world, ctx)
        return self._core.candidates_from_evidence(collected)

    async def _candidates(self, world: Any, ctx: Any, run: _RunState) -> list[str]:
        """Candidates inside a run, each detector seeing its runtime."""
        collected: dict[str, Detection | None] = {}
        for name, state in self.states.items():
            runtime = self._core.runtime_snapshot(run, name)
            collected[name] = await self._detect_one(state, world, ctx, runtime)
        return self._core.candidates_from_evidence(collected)

    async def _detect_one(
        self,
        state: AsyncState,
        world: Any,
        ctx: Any,
        runtime: Runtime | None = None,
    ) -> Detection | None:
        """Run one detector; a raising detector simply does not match.

        Inside a run the detector reads its cycle through
        :func:`get_runtime`; the context variable is scoped to this
        task, so concurrent machines never see each other's cycle.
        """
        try:
            detect = cast("Callable[..., Any]", state.detect)
            if runtime is None:
                if _detect_arity(detect) >= 2:
                    return cast("Detection", await detect(world, ctx))
                return cast("Detection", await detect(world))
            with _runtime_scope(runtime):
                if _detect_arity(detect) >= 2:
                    return cast("Detection", await detect(world, ctx))
                return cast("Detection", await detect(world))
        except Exception:  # a raising detector simply does not match
            return None

    async def _still_observed(
        self, current: str, world: Any, ctx: Any, run: _RunState
    ) -> bool:
        """Reobserve ``current`` right before its ``act()``, as sync."""
        runtime = self._core.runtime_snapshot(run, current, expected=run.cycle_expected)
        result = await self._detect_one(self.states[current], world, ctx, runtime)
        return self._core.record_detection(current, result)

    async def infer(
        self,
        world: Any,
        last: str | None = None,
        expected: str | Iterable[str] | None = None,
        ctx: Any = None,
    ) -> str:
        """Observe the current state. The world decides.

        The async twin of :meth:`Machine.infer`: the uniqueness guard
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
        return self._core.decide(await self.candidates(world, ctx), last, expected)

    async def observe(
        self,
        world: Any,
        last: str | None = None,
        expected: str | Iterable[str] | None = None,
        ctx: Any = None,
    ) -> str:
        """Return the observed state, applying the uniqueness guard.

        The async twin of :meth:`Machine.observe`, preferred name
        for :meth:`infer`.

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
        return await self.infer(world, last, expected, ctx)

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
    ) -> RunResult:
        """Run cycles until a final state, ``Done``, a stop, or an anomaly.

        The async twin of :meth:`Machine.run`, with the same job
        semantics: one job per machine, a second call raises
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
                observation. Returning true ends the job cleanly.
            sleep: Awaitable pause callback called with ``poll``
                seconds between cycles. The default is
                :func:`asyncio.sleep`. Pass a world-specific pause
                when waiting must pump that world's event loop.
            on_handoff: Optional async callback invoked with the
                :class:`Paused` declaration when a handoff state
                pauses the job. It owns the channel and the wait and
                returns true to continue inside this call, or false
                to stay paused for :meth:`resume`. Without a callback
                every handoff pause returns :class:`Paused` at once.
            on_unknown: Optional async callback invoked once per
                unknown episode, on its first cycle, as in
                :meth:`Machine.run`. Without it the episode warns on
                the ``expect_observe`` logger.

        Returns:
            :class:`Finished` with the ending state, or
            :class:`Paused` with the handoff state and its declared
            need when the job paused there.

        Raises:
            MachineAlreadyRan: If this machine already ran, including
                while paused at a handoff.
            Anomaly: As in :meth:`Machine.run`.
            ValueError: If ``max_cycles`` is not positive or ``poll``
                is negative.
        """
        run = self._core.begin_run(poll, max_cycles)
        return await self._execute(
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
    ) -> RunResult:
        """Continue a job paused at a handoff state.

        The async twin of :meth:`Machine.resume`: the same job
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
                observation. Returning true ends the job cleanly and
                forfeits any later resume.
            sleep: Awaitable pause callback, as in :meth:`run`.
            on_handoff: Optional async callback resolving a further
                handoff pause inside this call, as in :meth:`run`.
            on_unknown: Optional async unknown-episode callback, as
                in :meth:`run`.

        Returns:
            :class:`Finished` with the ending state, or
            :class:`Paused` when the job pauses at the next handoff.

        Raises:
            ResumeNotAllowed: If the job is not paused at a handoff.
            Anomaly: As in :meth:`run`.
            ValueError: If ``max_cycles`` is not positive or ``poll``
                is negative. The pause survives a rejected argument.
        """
        run = self._core.begin_resume(poll, max_cycles)
        return await self._execute(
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

    async def _execute(
        self,
        world: Any,
        ctx: Any,
        poll: float,
        on_anomaly: Callable[[Anomaly], None] | None,
        max_cycles: int | None,
        should_stop: Callable[[], bool] | None,
        sleep: Callable[[float], Awaitable[None]],
        on_handoff: Callable[[Paused], Awaitable[bool]] | None,
        on_unknown: Callable[[UnknownState], Awaitable[None]] | None,
        run: _RunState,
    ) -> RunResult:
        """Async loop: collect evidence, act, callback, sleep.

        Every decision comes from the shared core; this loop only
        does what is asynchronous by nature. Evidence collection is
        sequential, in declaration order.
        """
        core = self._core
        try:
            while max_cycles is None or run.cycles < max_cycles:
                run.cycles += 1
                try:
                    candidates = await self._candidates(world, ctx, run)
                    observed = core.observation(run, candidates)
                except Anomaly as e:
                    if on_anomaly:
                        on_anomaly(e)
                    raise
                if isinstance(observed, UnknownState):
                    if observed.cycles == 1:
                        if on_unknown is not None:
                            await on_unknown(observed)
                        else:
                            logger.warning("%s", observed.message)
                    await sleep(poll)
                    continue
                current = observed
                core.observe_decision(run, current)
                finished = core.pre_act(run, current, ctx, should_stop)
                if finished is not None:
                    return finished
                if core.reobserve_enabled(current) and not await self._still_observed(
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
                    outcome = await self.states[current].act(world, ctx)
                decision = core.act_decision(run, current, outcome)
                if isinstance(decision, Paused):
                    if on_handoff is not None and await on_handoff(decision):
                        core.handoff_resolved(run)
                        continue
                    return core.pause(decision)
                if decision is not None:
                    return decision
                await sleep(poll)
            raise Anomaly("max_cycles", str(max_cycles))
        except BaseException as exc:
            core.fail(exc)
            raise
