"""The asynchronous machine, twin of the synchronous one."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path
from typing import Any, cast

from expect_observe._collector import _Collector
from expect_observe.core import _CycleRecord, _RunState
from expect_observe.errors import Anomaly
from expect_observe.machine import _dashboard_url, _MachineBase
from expect_observe.runtime import Runtime, _runtime_scope
from expect_observe.state import AsyncState, _detect_arity
from expect_observe.types import (
    Cycle,
    Detection,
    Mode,
    Observation,
    Paused,
    RunResult,
    StateName,
    UnknownState,
    _outcome_label,
)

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
            "AsyncState",
            mode=mode,
            store=store,
            max_acts_per_state=max_acts_per_state,
            perpetual=perpetual,
            unknown_grace_cycles=unknown_grace_cycles,
            reobserve_before_act=reobserve_before_act,
            near_miss_max_missing=near_miss_max_missing,
        )

    async def candidates(self, world: Any, ctx: Any = None) -> list[StateName]:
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
        collected: dict[StateName, Detection | None] = {}
        for name, state in self.states.items():
            collected[name] = await self._detect_one(state, world, ctx)
        return self._core.candidates_from_evidence(collected)

    async def _candidates(
        self,
        world: Any,
        ctx: Any,
        run: _RunState,
        record: _CycleRecord | None = None,
    ) -> list[StateName]:
        """Candidates inside a run, each detector seeing its runtime.

        With a cycle record, each detector is timed into it and a
        raising detector leaves its error type name there. Without
        one, nothing is timed or copied. Sequential either way.
        """
        collected: dict[StateName, Detection | None] = {}
        for name, state in self.states.items():
            runtime = self._core.runtime_snapshot(run, name)
            if record is None:
                collected[name] = await self._detect_one(state, world, ctx, runtime)
            else:
                started = time.perf_counter()
                collected[name] = await self._detect_one(
                    state, world, ctx, runtime, record, name
                )
                record.detect_ms[name] = (time.perf_counter() - started) * 1000
        return self._core.candidates_from_evidence(collected)

    async def _detect_one(
        self,
        state: AsyncState,
        world: Any,
        ctx: Any,
        runtime: Runtime | None = None,
        record: _CycleRecord | None = None,
        name: StateName = "",
    ) -> Detection | None:
        """Run one detector; a raising detector simply does not match.

        Inside a run the detector reads its cycle through
        :func:`get_runtime`; the context variable is scoped to this
        task, so concurrent machines never see each other's cycle.
        With a cycle record, a raising detector also leaves its
        error type name in the record, never its message.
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
        except Exception as exc:  # a raising detector simply does not match
            if record is not None:
                record.detector_errors[name] = type(exc).__name__
            return None

    async def _still_observed(
        self,
        current: StateName,
        world: Any,
        ctx: Any,
        run: _RunState,
        record: _CycleRecord | None = None,
    ) -> bool:
        """Reobserve ``current`` right before its ``act()``, as sync.

        With a cycle record, the reobservation time adds to the
        state's ``detect_ms`` entry and a raising detector leaves
        its error type name in the record.
        """
        runtime = self._core.runtime_snapshot(run, current, expected=run.cycle_expected)
        if record is None:
            result = await self._detect_one(self.states[current], world, ctx, runtime)
        else:
            started = time.perf_counter()
            result = await self._detect_one(
                self.states[current], world, ctx, runtime, record, current
            )
            elapsed = (time.perf_counter() - started) * 1000
            record.detect_ms[current] = record.detect_ms.get(current, 0.0) + elapsed
        return self._core.record_detection(current, result)

    async def _emit_cycle(
        self,
        collector: _Collector | None,
        record: _CycleRecord | None,
    ) -> None:
        """Hand one finished cycle to the callback, exactly once.

        Marked emitted before the call, so a callback that raises
        is never retried: it ends the run, loudly, instead of a
        journal silently missing cycles.
        """
        if (
            collector is None
            or not collector.has("cycle")
            or record is None
            or record.emitted
        ):
            return
        record.emitted = True
        await collector.emit_async("cycle", record.build(self.name))

    async def _emit_observation(
        self,
        collector: _Collector | None,
        run: _RunState,
        candidates: tuple[StateName, ...],
    ) -> None:
        """Hand one observation to the callback, pre-act.

        The async twin of the sync helper: every observation
        reports, confirmed, unknown, or ambiguous, only when the
        caller passed ``on_observe`` is anything copied or built,
        and a callback that raises ends the run before the
        action, like ``on_cycle``.
        """
        if collector is None or not collector.has("observe"):
            return
        await collector.emit_async(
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

    async def infer(
        self,
        world: Any,
        last: StateName | None = None,
        expected: StateName | Iterable[StateName] | None = None,
        ctx: Any = None,
    ) -> StateName:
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
        last: StateName | None = None,
        expected: StateName | Iterable[StateName] | None = None,
        ctx: Any = None,
    ) -> StateName:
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
        on_cycle: Callable[[Cycle], Awaitable[None]] | None = None,
        on_observe: Callable[[Observation], Awaitable[None]] | None = None,
        dashboard: bool | int | str | None = None,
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
            need when the job paused there.

        Raises:
            MachineAlreadyRan: If this machine already ran, including
                while paused at a handoff.
            Anomaly: As in :meth:`Machine.run`.
            DashboardNotInstalled: As in :meth:`Machine.run`. The
                run does not start.
            DashboardPortInUse: As in :meth:`Machine.run`. The run
                does not start.
            ValueError: If ``max_cycles`` is not positive, ``poll``
                is negative, or ``dashboard`` is not a usable target.
            TypeError: If ``dashboard`` is not a bool, a port, or a
                URL.
        """
        url = _dashboard_url(dashboard)
        bound = None
        try:
            run = self._core.begin_run(poll, max_cycles)
            if url is not None:
                from expect_observe.watch import open_async_dashboard

                bound = open_async_dashboard(self, url, on_observe, on_cycle)
            collector = _Collector.create(
                on_anomaly,
                on_handoff,
                on_unknown,
                bound.on_cycle if bound is not None else on_cycle,
                bound.on_observe if bound is not None else on_observe,
            )
            return await self._execute(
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
                await bound.close()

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
        dashboard: bool | int | str | None = None,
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
            :class:`Paused` when the job pauses at the next handoff.

        Raises:
            ResumeNotAllowed: If the job is not paused at a handoff.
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
                from expect_observe.watch import open_async_dashboard

                bound = open_async_dashboard(self, url, on_observe, on_cycle)
            collector = _Collector.create(
                on_anomaly,
                on_handoff,
                on_unknown,
                bound.on_cycle if bound is not None else on_cycle,
                bound.on_observe if bound is not None else on_observe,
            )
            return await self._execute(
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
                await bound.close()

    async def _execute(
        self,
        world: Any,
        ctx: Any,
        poll: float,
        max_cycles: int | None,
        should_stop: Callable[[], bool] | None,
        sleep: Callable[[float], Awaitable[None]],
        collector: _Collector | None,
        run: _RunState,
    ) -> RunResult:
        """Async loop: collect evidence, act, callback, sleep.

        Every decision comes from the shared core; this loop only
        does what is asynchronous by nature. Evidence collection is
        sequential, in declaration order. With ``on_cycle``, each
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
                    candidates = await self._candidates(world, ctx, run, record)
                    if record is not None:
                        record.candidates = tuple(candidates)
                        record.evidence = {
                            name: dict(checks) for name, checks in core.evidence.items()
                        }
                    decision = core.observation(run, candidates)
                    if record is not None:
                        record.observed = decision.current
                    await self._emit_observation(collector, run, decision.candidates)
                    if decision.anomaly is not None:
                        await self._emit_cycle(collector, record)
                        if collector is not None:
                            collector.emit_if_truthy("anomaly", decision.anomaly)
                        raise decision.anomaly
                    if decision.unknown is not None:
                        await self._emit_cycle(collector, record)
                        if decision.unknown.cycles == 1:
                            if collector is not None and collector.has("unknown"):
                                await collector.emit_async("unknown", decision.unknown)
                            else:
                                logger.warning("%s", decision.unknown.message)
                        await sleep(poll)
                        continue
                    current = decision.current
                    assert current is not None  # confirmed: one candidate
                    core.observe_decision(run, current)
                    finished = core.pre_act(run, current, ctx, should_stop)
                    if finished is not None:
                        await self._emit_cycle(collector, record)
                        return finished
                    if core.reobserve_enabled(
                        current
                    ) and not await self._still_observed(
                        current, world, ctx, run, record
                    ):
                        # The world changed between observation and
                        # action: never act on a stale state, consume no
                        # budget, and restart observing at once.
                        if record is not None:
                            record.outcome = "aborted"
                        await self._emit_cycle(collector, record)
                        continue
                    core.act_guard(run, current)
                    runtime = core.runtime_snapshot(
                        run, current, expected=run.cycle_expected
                    )
                    if record is None:
                        with _runtime_scope(runtime):
                            outcome = await self.states[current].act(world, ctx)
                    else:
                        started = time.perf_counter()
                        try:
                            with _runtime_scope(runtime):
                                outcome = await self.states[current].act(world, ctx)
                        finally:
                            record.act_ms = (time.perf_counter() - started) * 1000
                        record.outcome = _outcome_label(outcome)
                    decision = core.act_decision(run, current, outcome)
                    await self._emit_cycle(collector, record)
                    if isinstance(decision, Paused):
                        if (
                            collector is not None
                            and collector.has("handoff")
                            and await collector.emit_async("handoff", decision)
                        ):
                            core.handoff_resolved(run)
                            continue
                        return core.pause(decision)
                    if decision is not None:
                        return decision
                    await sleep(poll)
                except BaseException:
                    # Anomaly, a raising action or callback: the
                    # cycle still reports, once, before the failure
                    # ends the job. An already emitted record is
                    # not repeated.
                    await self._emit_cycle(collector, record)
                    raise
            raise Anomaly("max_cycles", str(max_cycles))
        except BaseException as exc:
            core.fail(exc)
            raise
