"""The run loop: :func:`run_cycles` and its async twin.

The sync machine runs :func:`run_cycles`, which calls detectors,
actions, callbacks, and sleep directly. The async machine runs
:func:`run_cycles_async`, the same loop with each of those calls
awaited. The two are kept line for line alike: a change to one
belongs in the other. Every decision comes from the core, and the
steps that do not call user code are shared helpers at the bottom.
"""

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast

from expect_observe._core import Core, CycleRecord, RunState
from expect_observe.errors import Anomaly
from expect_observe.runtime import Runtime, runtime_scope
from expect_observe.state import AsyncState, State, detect_arity
from expect_observe.types import (
    Cycle,
    Detection,
    Observation,
    Paused,
    RunResult,
    StateName,
    UnknownState,
    outcome_label,
)

_logger = logging.getLogger("expect_observe")


@dataclass(frozen=True, kw_only=True)
class RunSettings:
    """What one ``run()`` or ``resume()`` call asked for, besides world and context.

    The sync machine fills it with plain callbacks for
    :func:`run_cycles`, and the async one with awaitable ones for
    :func:`run_cycles_async`.
    """

    poll: float
    max_cycles: int | None
    sleep: Callable[[float], Any]
    on_anomaly: Callable[[Anomaly], None] | None
    should_stop: Callable[[], bool] | None
    on_handoff: Callable[[Paused], Any] | None
    on_unknown: Callable[[UnknownState], Any] | None
    on_cycle: Callable[[Cycle], Any] | None
    on_observe: Callable[[Observation], Any] | None


def run_cycles(
    core: Core,
    world: Any,
    ctx: Any,
    run: RunState,
    settings: RunSettings,
) -> RunResult:
    """The loop: collect evidence, act, callback, sleep.

    Every decision comes from the core; this loop only sequences
    the calls that leave the library. With ``on_cycle``, each turn
    fills a cycle record as it unfolds and emits it exactly once on
    every way out, before the other callbacks and the pause between
    cycles. Without it, no record exists and nothing is copied.
    """
    try:
        while settings.max_cycles is None or run.cycles < settings.max_cycles:
            run.cycles += 1
            record = _new_record(run, settings)
            try:
                matched = matched_states(core, world, ctx, run, record)
                _note_matched(core, record, matched)
                decision = core.observation(run, matched)
                if record is not None:
                    record.observed = decision.current
                _emit_observation(core, settings.on_observe, run, decision.candidates)
                if decision.anomaly is not None:
                    _emit_cycle(core, settings.on_cycle, record)
                    if settings.on_anomaly:
                        settings.on_anomaly(decision.anomaly)
                    raise decision.anomaly
                if decision.unknown is not None:
                    _emit_cycle(core, settings.on_cycle, record)
                    if decision.unknown.cycles == 1:
                        if settings.on_unknown is not None:
                            settings.on_unknown(decision.unknown)
                        else:
                            _logger.warning("%s", decision.unknown.message)
                    settings.sleep(settings.poll)
                    continue
                current = decision.current
                assert current is not None  # confirmed: one candidate
                core.observe_decision(run, current)
                finished = core.pre_act(current, ctx, settings.should_stop)
                if finished is not None:
                    _emit_cycle(core, settings.on_cycle, record)
                    return finished
                state = cast("State", core.states[current])
                if core.reobserve_enabled(current):
                    runtime = core.runtime_snapshot(
                        run, current, expected=run.cycle_expected
                    )
                    result = _detect(state, world, ctx, runtime, record, current)
                    if not core.record_detection(current, result):
                        # The world changed between observation and
                        # action: never act on a stale state, consume
                        # no budget, and restart observing at once.
                        if record is not None:
                            record.outcome = "aborted"
                        _emit_cycle(core, settings.on_cycle, record)
                        continue
                core.act_guard(run, current)
                runtime = core.runtime_snapshot(
                    run, current, expected=run.cycle_expected
                )
                started = _clock(record)
                try:
                    with runtime_scope(runtime):
                        outcome = state.act(world, ctx)
                finally:
                    if record is not None:
                        record.act_ms = (time.perf_counter() - started) * 1000
                if record is not None:
                    record.outcome = outcome_label(outcome)
                decision = core.act_decision(run, current, outcome)
                _emit_cycle(core, settings.on_cycle, record)
                if isinstance(decision, Paused):
                    if settings.on_handoff is not None and (
                        settings.on_handoff(decision)
                    ):
                        core.handoff_resolved(run)
                        continue
                    return core.pause(decision)
                if decision is not None:
                    return decision
                settings.sleep(settings.poll)
            except BaseException:
                # Anomaly, a raising action or callback, a stop check
                # that raised: the cycle still reports, once, before
                # the failure ends the execution. An already emitted
                # record is not repeated.
                _emit_cycle(core, settings.on_cycle, record)
                raise
        raise Anomaly("max_cycles", str(settings.max_cycles))
    except BaseException as exc:
        core.fail(exc)
        raise


async def run_cycles_async(
    core: Core,
    world: Any,
    ctx: Any,
    run: RunState,
    settings: RunSettings,
) -> RunResult:
    """Async twin of :func:`run_cycles`, awaiting each call into user code."""
    try:
        while settings.max_cycles is None or run.cycles < settings.max_cycles:
            run.cycles += 1
            record = _new_record(run, settings)
            try:
                matched = await matched_states_async(core, world, ctx, run, record)
                _note_matched(core, record, matched)
                decision = core.observation(run, matched)
                if record is not None:
                    record.observed = decision.current
                await _emit_observation_async(
                    core, settings.on_observe, run, decision.candidates
                )
                if decision.anomaly is not None:
                    await _emit_cycle_async(core, settings.on_cycle, record)
                    if settings.on_anomaly:
                        settings.on_anomaly(decision.anomaly)
                    raise decision.anomaly
                if decision.unknown is not None:
                    await _emit_cycle_async(core, settings.on_cycle, record)
                    if decision.unknown.cycles == 1:
                        if settings.on_unknown is not None:
                            await settings.on_unknown(decision.unknown)
                        else:
                            _logger.warning("%s", decision.unknown.message)
                    await settings.sleep(settings.poll)
                    continue
                current = decision.current
                assert current is not None  # confirmed: one candidate
                core.observe_decision(run, current)
                finished = core.pre_act(current, ctx, settings.should_stop)
                if finished is not None:
                    await _emit_cycle_async(core, settings.on_cycle, record)
                    return finished
                state = cast("AsyncState", core.states[current])
                if core.reobserve_enabled(current):
                    runtime = core.runtime_snapshot(
                        run, current, expected=run.cycle_expected
                    )
                    result = await _detect_async(
                        state, world, ctx, runtime, record, current
                    )
                    if not core.record_detection(current, result):
                        # The world changed between observation and
                        # action: never act on a stale state, consume
                        # no budget, and restart observing at once.
                        if record is not None:
                            record.outcome = "aborted"
                        await _emit_cycle_async(core, settings.on_cycle, record)
                        continue
                core.act_guard(run, current)
                runtime = core.runtime_snapshot(
                    run, current, expected=run.cycle_expected
                )
                started = _clock(record)
                try:
                    with runtime_scope(runtime):
                        outcome = await state.act(world, ctx)
                finally:
                    if record is not None:
                        record.act_ms = (time.perf_counter() - started) * 1000
                if record is not None:
                    record.outcome = outcome_label(outcome)
                decision = core.act_decision(run, current, outcome)
                await _emit_cycle_async(core, settings.on_cycle, record)
                if isinstance(decision, Paused):
                    if settings.on_handoff is not None and (
                        await settings.on_handoff(decision)
                    ):
                        core.handoff_resolved(run)
                        continue
                    return core.pause(decision)
                if decision is not None:
                    return decision
                await settings.sleep(settings.poll)
            except BaseException:
                # Anomaly, a raising action or callback, a stop check
                # that raised: the cycle still reports, once, before
                # the failure ends the execution. An already emitted
                # record is not repeated.
                await _emit_cycle_async(core, settings.on_cycle, record)
                raise
        raise Anomaly("max_cycles", str(settings.max_cycles))
    except BaseException as exc:
        core.fail(exc)
        raise


def matched_states(
    core: Core,
    world: Any,
    ctx: Any,
    run: RunState | None = None,
    record: CycleRecord | None = None,
) -> list[StateName]:
    """Every state whose ``detect()`` matches, in declaration order.

    Detectors run one at a time, so every piece of evidence in one
    observation comes from the same logical instant of the world.
    Inside a run each detector sees its runtime; outside one it has
    none, and :func:`get_runtime` raises in the detector.
    """
    collected: dict[StateName, Detection | None] = {}
    for name, state in core.states.items():
        runtime = core.runtime_snapshot(run, name) if run is not None else None
        collected[name] = _detect(
            cast("State", state), world, ctx, runtime, record, name
        )
    return core.matched_from_evidence(collected)


async def matched_states_async(
    core: Core,
    world: Any,
    ctx: Any,
    run: RunState | None = None,
    record: CycleRecord | None = None,
) -> list[StateName]:
    """Async twin of :func:`matched_states`."""
    collected: dict[StateName, Detection | None] = {}
    for name, state in core.states.items():
        runtime = core.runtime_snapshot(run, name) if run is not None else None
        collected[name] = await _detect_async(
            cast("AsyncState", state), world, ctx, runtime, record, name
        )
    return core.matched_from_evidence(collected)


def _detect(
    state: State,
    world: Any,
    ctx: Any,
    runtime: Runtime | None,
    record: CycleRecord | None,
    name: StateName,
) -> Detection | None:
    """Run one detector; a raising detector simply does not match.

    With a cycle record, the detector is timed into it and a raising
    detector leaves its error type name there, never its message.
    """
    started = _clock(record)
    try:
        args = _detect_args(state, world, ctx)
        if runtime is None:
            return state.detect(*args)
        with runtime_scope(runtime):
            return state.detect(*args)
    except Exception as exc:  # a raising detector simply does not match
        if record is not None:
            record.detector_errors[name] = type(exc).__name__
        return None
    finally:
        _note_detect_time(record, name, started)


async def _detect_async(
    state: AsyncState,
    world: Any,
    ctx: Any,
    runtime: Runtime | None,
    record: CycleRecord | None,
    name: StateName,
) -> Detection | None:
    """Async twin of :func:`_detect`."""
    started = _clock(record)
    try:
        args = _detect_args(state, world, ctx)
        if runtime is None:
            return await state.detect(*args)
        with runtime_scope(runtime):
            return await state.detect(*args)
    except Exception as exc:  # a raising detector simply does not match
        if record is not None:
            record.detector_errors[name] = type(exc).__name__
        return None
    finally:
        _note_detect_time(record, name, started)


def _emit_observation(
    core: Core,
    on_observe: Callable[[Observation], Any] | None,
    run: RunState,
    candidates: tuple[StateName, ...],
) -> None:
    """Hand one observation to the callback, pre-act.

    Every observation reports, confirmed, unknown, or ambiguous:
    the surviving candidates say which, and the evidence and near
    misses travel either way. Only when the caller passed
    ``on_observe`` is anything copied or built. A callback that
    raises ends the run, like ``on_cycle``: a watcher failing
    silently is worse than a run failing loudly, and the action
    never runs on a cycle whose observation could not be reported.
    """
    if on_observe is not None:
        on_observe(_observation(core, run, candidates))


async def _emit_observation_async(
    core: Core,
    on_observe: Callable[[Observation], Awaitable[Any]] | None,
    run: RunState,
    candidates: tuple[StateName, ...],
) -> None:
    """Async twin of :func:`_emit_observation`."""
    if on_observe is not None:
        await on_observe(_observation(core, run, candidates))


def _emit_cycle(
    core: Core,
    on_cycle: Callable[[Cycle], Any] | None,
    record: CycleRecord | None,
) -> None:
    """Hand one finished cycle to the callback, exactly once.

    Marked emitted before the call, so a callback that raises is
    never retried: it ends the run, loudly, instead of a journal
    silently missing cycles. An execution that ends this way cannot
    resume, like any other failure inside the loop.
    """
    if on_cycle is None or record is None or record.emitted:
        return
    record.emitted = True
    on_cycle(record.build(core.name))


async def _emit_cycle_async(
    core: Core,
    on_cycle: Callable[[Cycle], Awaitable[Any]] | None,
    record: CycleRecord | None,
) -> None:
    """Async twin of :func:`_emit_cycle`."""
    if on_cycle is None or record is None or record.emitted:
        return
    record.emitted = True
    await on_cycle(record.build(core.name))


def _new_record(run: RunState, settings: RunSettings) -> CycleRecord | None:
    """A record for this turn when ``on_cycle`` will receive it."""
    if settings.on_cycle is None:
        return None
    return CycleRecord(cycle=run.cycles, expected=run.expected)


def _note_matched(
    core: Core, record: CycleRecord | None, matched: list[StateName]
) -> None:
    """Copy the matched states and their evidence into the record."""
    if record is None:
        return
    record.matched = tuple(matched)
    record.evidence = {name: dict(checks) for name, checks in core.evidence.items()}


def _detect_args(state: State | AsyncState, world: Any, ctx: Any) -> tuple[Any, ...]:
    """A Mealy detector, two parameters, also receives the context."""
    detect = cast("Callable[..., Any]", state.detect)
    return (world, ctx) if detect_arity(detect) >= 2 else (world,)


def _clock(record: CycleRecord | None) -> float:
    """Read the clock only when a record will keep the timing."""
    return time.perf_counter() if record is not None else 0.0


def _note_detect_time(
    record: CycleRecord | None, name: StateName, started: float
) -> None:
    """Add one detector's elapsed time to the record, if any."""
    if record is not None:
        elapsed = (time.perf_counter() - started) * 1000
        record.detect_ms[name] = record.detect_ms.get(name, 0.0) + elapsed


def _observation(
    core: Core, run: RunState, candidates: tuple[StateName, ...]
) -> Observation:
    """The observation handed to ``on_observe``."""
    return Observation(
        machine=core.name,
        cycle=run.cycles,
        candidates=candidates,
        evidence={name: dict(checks) for name, checks in core.evidence.items()},
        expected=run.expected,
        near_misses=core.near_misses(),
    )
