"""The asynchronous machine, twin of the synchronous one."""

import asyncio
import contextlib
import logging
import sys
import time
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path
from typing import Any, cast

from expect_observe.core import _CycleRecord, _RunState
from expect_observe.errors import Anomaly
from expect_observe.machine import _dashboard_url, _MachineBase
from expect_observe.observers import _AsyncTopic, _raise_cleanup_errors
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
    :func:`asyncio.sleep`, and registered observers are awaited.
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
        self._pending_observer_tasks: set[asyncio.Task[None]] = set()
        self._last_observer_task: asyncio.Task[None] | None = None
        self._fire_and_forget_base_errors: list[BaseException] = []
        self._observe_topic: _AsyncTopic[Observation] = self._make_topic()
        self._cycle_topic: _AsyncTopic[Cycle] = self._make_topic()
        self._unknown_topic: _AsyncTopic[UnknownState] = self._make_topic()
        self._anomaly_topic: _AsyncTopic[Anomaly] = self._make_topic()
        self._terminal_topic: _AsyncTopic[RunResult] = self._make_topic()

    def _make_topic(self) -> _AsyncTopic[Any]:
        return _AsyncTopic(
            self._record_suppressed_observer_error, self._schedule_fire_and_forget
        )

    def _schedule_fire_and_forget(
        self, observer: Callable[[Any], Awaitable[None]], event: Any
    ) -> None:
        previous = self._last_observer_task

        async def deliver() -> None:
            if previous is not None:
                with contextlib.suppress(BaseException):
                    await previous
            try:
                await observer(event)
            except Exception as exc:
                self._record_suppressed_observer_error(exc)
            except BaseException as exc:
                self._fire_and_forget_base_errors.append(exc)

        task = asyncio.create_task(deliver())
        self._pending_observer_tasks.add(task)
        self._last_observer_task = task

        def completed(done: asyncio.Task[None]) -> None:
            self._pending_observer_tasks.discard(done)
            try:
                error = done.exception()
            except BaseException as exc:
                self._fire_and_forget_base_errors.append(exc)
            else:
                if error is not None and not isinstance(error, Exception):
                    self._fire_and_forget_base_errors.append(error)

        task.add_done_callback(completed)

    async def _drain_async_observers(self) -> BaseException | None:
        while self._pending_observer_tasks:
            tasks = tuple(self._pending_observer_tasks)
            await asyncio.gather(*tasks, return_exceptions=True)
            self._pending_observer_tasks.difference_update(tasks)
        self._last_observer_task = None
        errors, self._fire_and_forget_base_errors = (
            self._fire_and_forget_base_errors,
            [],
        )
        if errors:
            return BaseExceptionGroup("fire-and-forget observer failures", errors)
        return None

    def on_observe(
        self,
        observer: Callable[[Observation], Awaitable[None]],
        *,
        wait: bool = False,
        suppress: bool = True,
    ) -> Callable[[], None]:
        """Register an observer invoked after each observation, before acting.

        Delivery defaults to ``wait=False, suppress=True``. The valid modes
        are waited and suppressed, waited and unsuppressed, or fire-and-forget
        and suppressed. ``wait=False, suppress=False`` is rejected during
        registration. Fire-and-forget exceptions are recorded, and its
        ``BaseException`` failures are surfaced as a ``BaseExceptionGroup``
        when ``run()`` or ``resume()`` drains pending observers.
        """
        return self._observe_topic.add(observer, wait=wait, suppress=suppress)

    def on_cycle(
        self,
        observer: Callable[[Cycle], Awaitable[None]],
        *,
        wait: bool = False,
        suppress: bool = True,
    ) -> Callable[[], None]:
        """Register an observer of finished cycles.

        Defaults are ``wait=False, suppress=True``. The valid modes are waited
        and suppressed, waited and unsuppressed, or fire-and-forget and
        suppressed; ``wait=False, suppress=False`` is rejected. Fire-and-forget
        deliveries drain at the end of ``run()`` or ``resume()``.
        """
        return self._cycle_topic.add(observer, wait=wait, suppress=suppress)

    def on_unknown(
        self,
        observer: Callable[[UnknownState], Awaitable[None]],
        *,
        wait: bool = False,
        suppress: bool = True,
    ) -> Callable[[], None]:
        """Register an observer of the first cycle of each unknown episode.

        Defaults are ``wait=False, suppress=True``. The valid modes are waited
        and suppressed, waited and unsuppressed, or fire-and-forget and
        suppressed; ``wait=False, suppress=False`` is rejected. Fire-and-forget
        deliveries drain at the end of ``run()`` or ``resume()``.
        """
        return self._unknown_topic.add(observer, wait=wait, suppress=suppress)

    def on_anomaly(
        self,
        observer: Callable[[Anomaly], Awaitable[None]],
        *,
        wait: bool = False,
        suppress: bool = True,
    ) -> Callable[[], None]:
        """Register an anomaly observer.

        Defaults are ``wait=False, suppress=True``. The valid modes are waited
        and suppressed, waited and unsuppressed, or fire-and-forget and
        suppressed; ``wait=False, suppress=False`` is rejected. Fire-and-forget
        deliveries drain at the end of ``run()`` or ``resume()``.
        """
        return self._anomaly_topic.add(observer, wait=wait, suppress=suppress)

    def on_terminal(
        self,
        observer: Callable[[RunResult], Awaitable[None]],
        *,
        wait: bool = False,
        suppress: bool = True,
    ) -> Callable[[], None]:
        """Register an observer of returned results.

        Defaults are ``wait=False, suppress=True``. The valid modes are waited
        and suppressed, waited and unsuppressed, or fire-and-forget and
        suppressed; ``wait=False, suppress=False`` is rejected. Fire-and-forget
        deliveries drain at the end of ``run()`` or ``resume()``.
        """
        return self._terminal_topic.add(observer, wait=wait, suppress=suppress)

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
        record: _CycleRecord | None,
        run: _RunState,
    ) -> None:
        """Emit one finished cycle at most once."""
        if record is None or record.emitted:
            return
        record.emitted = True
        if self._cycle_topic:
            event = record.build(self.name)
            state = record.observed or run.last
            if state is None:
                await self._cycle_topic.emit(event)
            else:
                runtime = self._core.runtime_snapshot(
                    run, state, expected=run.cycle_expected
                )
                with _runtime_scope(runtime):
                    await self._cycle_topic.emit(event)

    async def _emit_observation(
        self,
        run: _RunState,
        candidates: tuple[StateName, ...],
    ) -> None:
        """Emit an observation before acting, when observed."""
        if not self._observe_topic:
            return
        event = Observation(
            machine=self.name,
            cycle=run.cycles,
            candidates=candidates,
            evidence={
                name: dict(checks) for name, checks in self._core.evidence.items()
            },
            expected=run.expected,
            near_misses=self._core.near_misses(),
        )
        if len(candidates) == 1:
            runtime = self._core.runtime_snapshot(run, candidates[0])
            with _runtime_scope(runtime):
                await self._observe_topic.emit(event)
        else:
            await self._observe_topic.emit(event)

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
        max_cycles: int | None = 1000,
        should_stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        dashboard: bool | int | str | None = None,
    ) -> RunResult:
        """Run cycles until a final state, ``Done``, a stop, or an anomaly.

        The async twin of :meth:`Machine.run`, with the same job
        semantics: one job per machine, a second call raises
        :class:`MachineAlreadyRan` even while paused, handoff states
        pause with a declared need, and perpetual mode rests until
        stopped. Only the loop differs: evidence, actions, the
        observers, and sleeping are awaited.

        Args:
            world: The observed object passed to ``detect()`` and
                ``act()``. The framework calls no method on it.
            ctx: Context shared with detectors and actions, including
                the stop signal keys and attributes of
                :meth:`Machine.run`.
            poll: Seconds to pause between cycles, handed to
                ``sleep``.
            max_cycles: Hard cap on cycles before an anomaly. ``None``
                turns the cap off.
            should_stop: Optional callable checked after each
                observation. Returning true ends the job cleanly.
            sleep: Awaitable pause callback called with ``poll``
                seconds between cycles. The default is
                :func:`asyncio.sleep`. Pass a world-specific pause
                when waiting must pump that world's event loop.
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
        unsubscribe: list[Callable[[], None]] = []
        try:
            run = self._core.begin_run(poll, max_cycles)
            if url is not None:
                from expect_observe.watch import open_async_dashboard

                bound = open_async_dashboard(self, url)
                unsubscribe.append(self.on_observe(bound.on_observe, wait=True))
                unsubscribe.append(self.on_cycle(bound.on_cycle, wait=True))
            result = await self._execute(
                world,
                ctx,
                poll,
                max_cycles,
                should_stop,
                sleep,
                run,
            )
            await self._terminal_topic.emit(result)
            return result
        finally:
            active_error = sys.exc_info()[1]
            cleanup_errors: list[BaseException] = []
            try:
                for remove in unsubscribe:
                    remove()
                if bound is not None:
                    try:
                        await bound.close()
                    except BaseException as exc:
                        cleanup_errors.append(exc)
            finally:
                error = await self._drain_async_observers()
                if error is not None:
                    cleanup_errors.append(error)
            if active_error is None and cleanup_errors:
                self._core.fail(cleanup_errors[0])
            _raise_cleanup_errors(active_error, cleanup_errors)

    async def resume(
        self,
        world: Any,
        ctx: Any,
        poll: float = 3.0,
        max_cycles: int | None = 1000,
        should_stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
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
            max_cycles: Hard cap on cycles in this resumed stretch.
                ``None`` turns the cap off.
            should_stop: Optional callable checked after each
                observation. Returning true ends the job cleanly and
                forfeits any later resume.
            sleep: Awaitable pause callback, as in :meth:`run`.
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
        unsubscribe: list[Callable[[], None]] = []
        try:
            run = self._core.begin_resume(poll, max_cycles)
            if url is not None:
                from expect_observe.watch import open_async_dashboard

                bound = open_async_dashboard(self, url)
                unsubscribe.append(self.on_observe(bound.on_observe, wait=True))
                unsubscribe.append(self.on_cycle(bound.on_cycle, wait=True))
            result = await self._execute(
                world,
                ctx,
                poll,
                max_cycles,
                should_stop,
                sleep,
                run,
            )
            await self._terminal_topic.emit(result)
            return result
        finally:
            active_error = sys.exc_info()[1]
            cleanup_errors: list[BaseException] = []
            try:
                for remove in unsubscribe:
                    remove()
                if bound is not None:
                    try:
                        await bound.close()
                    except BaseException as exc:
                        cleanup_errors.append(exc)
            finally:
                error = await self._drain_async_observers()
                if error is not None:
                    cleanup_errors.append(error)
            if active_error is None and cleanup_errors:
                self._core.fail(cleanup_errors[0])
            _raise_cleanup_errors(active_error, cleanup_errors)

    async def _execute(
        self,
        world: Any,
        ctx: Any,
        poll: float,
        max_cycles: int | None,
        should_stop: Callable[[], bool] | None,
        sleep: Callable[[float], Awaitable[None]],
        run: _RunState,
    ) -> RunResult:
        """Async loop: collect evidence, act, notify observers, sleep.

        Every decision comes from the shared core; this loop only
        does what is asynchronous by nature. Evidence collection is
        sequential, in declaration order. With observation or cycle
        observers, each turn fills a cycle record as it unfolds and
        emits it exactly once on every way out, before the other topics
        and the pause between cycles. Without either, no record exists
        and nothing is timed or copied.
        """
        core = self._core
        try:
            while max_cycles is None or run.cycles < max_cycles:
                run.cycles += 1
                record = (
                    _CycleRecord(cycle=run.cycles, expected=run.expected)
                    if self._observe_topic or self._cycle_topic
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
                    await self._emit_observation(run, decision.candidates)
                    if decision.anomaly is not None:
                        await self._emit_cycle(record, run)
                        raise decision.anomaly
                    if decision.unknown is not None:
                        await self._emit_cycle(record, run)
                        if decision.unknown.cycles == 1:
                            if self._unknown_topic:
                                await self._unknown_topic.emit(decision.unknown)
                            else:
                                logger.warning("%s", decision.unknown.message)
                        await sleep(poll)
                        continue
                    current = decision.current
                    assert current is not None  # confirmed: one candidate
                    core.observe_decision(run, current)
                    finished = core.pre_act(run, current, ctx, should_stop)
                    if finished is not None:
                        await self._emit_cycle(record, run)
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
                        await self._emit_cycle(record, run)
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
                    await self._emit_cycle(record, run)
                    if isinstance(decision, Paused):
                        return core.pause(decision)
                    if decision is not None:
                        return decision
                    await sleep(poll)
                except BaseException:
                    # Anomaly, a raising action or observer: the
                    # cycle still reports, once, before the failure
                    # ends the job. An already emitted record is
                    # not repeated.
                    await self._emit_cycle(record, run)
                    raise
            raise Anomaly("max_cycles", str(max_cycles))
        except BaseException as exc:
            if isinstance(exc, Anomaly):
                try:
                    await self._anomaly_topic.emit(exc)
                except BaseException as observer_exc:
                    core.fail(observer_exc)
                    raise
            core.fail(exc)
            raise
