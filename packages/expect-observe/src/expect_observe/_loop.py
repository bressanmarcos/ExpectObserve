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
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from expect_observe._core import (
    Core,
    CycleRecord,
    ObservationDecision,
    RunState,
    Turn,
)
from expect_observe._events import Events, Subscribers
from expect_observe.errors import Anomaly
from expect_observe.runtime import Runtime, runtime_scope
from expect_observe.state import AsyncState, State, detect_arity
from expect_observe.types import (
    Detection,
    Finished,
    Observation,
    Paused,
    RunResult,
    StateName,
    outcome_label,
)

_logger = logging.getLogger("expect_observe")


@dataclass(frozen=True, kw_only=True)
class RunSettings:
    """What one call asked for, besides world and context.

    The sync machine fills it with a plain ``sleep`` for
    :func:`run_cycles`, and the async one with an awaitable one for
    :func:`run_cycles_async`. ``step`` is set by ``one_step()``, which
    stops once a state is confirmed for its action, and with
    ``every_observation`` at every observation.
    """

    poll: float
    max_cycles: int | None
    sleep: Callable[[float], Any]
    should_stop: Callable[[], bool] | None
    step: bool = False
    every_observation: bool = False


def run_cycles(
    core: Core,
    events: Events,
    world: Any,
    ctx: Any,
    run: RunState,
    settings: RunSettings,
) -> RunResult | None:
    """The loop: collect evidence, act, callback, sleep.

    Every decision comes from the core; this loop only sequences
    the calls that leave the library. Each turn observes, then
    acts on the confirmed state or settles what the observation
    earned. A stepping call stops between the two, returns
    ``None``, and leaves the turn with the core: the next call
    finishes it first. With an ``on_cycle`` subscriber, each turn
    fills a cycle record as it unfolds and emits it exactly once on
    every way out, before the other events and the pause between
    cycles. Without one, no record exists and nothing is copied.
    """
    try:
        while True:
            turn, run.pending = run.pending, None
            record = None if turn is None else turn.record
            try:
                if turn is None:
                    _check_cycles(run, settings)
                    run.cycles += 1
                    record = _new_record(run, events)
                    turn = _observe(core, events, world, ctx, run, settings, record)
                    if isinstance(turn, Finished):
                        return turn
                    if _stops(settings, turn):
                        core.hold(run, turn)
                        return None
                result = _rest_of_turn(core, events, world, ctx, run, settings, turn)
            except BaseException:
                # Anomaly, a raising action or callback, a stop check
                # that raised: the cycle still reports, once, before
                # the failure ends the execution. An already emitted
                # record is not repeated.
                _emit_cycle(core, events.cycle, record)
                raise
            if result is not None:
                return result
    except BaseException as exc:
        core.fail(exc)
        raise


def _observe(
    core: Core,
    events: Events,
    world: Any,
    ctx: Any,
    run: RunState,
    settings: RunSettings,
    record: CycleRecord | None,
) -> Turn | Finished:
    """Observe and report; a confirmed state may already end the execution."""
    matched = matched_states(core, world, ctx, run, record)
    _note_matched(core, record, matched)
    decision = core.observation(run, matched)
    if record is not None:
        record.observed = decision.current
    _emit_observation(core, events.observe, run, decision.candidates)
    finished = _confirm(core, run, settings, decision)
    if finished is not None:
        _emit_cycle(core, events.cycle, record)
        return finished
    return Turn(record, decision)


def _rest_of_turn(
    core: Core,
    events: Events,
    world: Any,
    ctx: Any,
    run: RunState,
    settings: RunSettings,
    turn: Turn,
) -> RunResult | None:
    """Act on the confirmed state, or settle what the observation earned.

    Returns the end of the execution, or ``None`` to keep cycling.
    """
    decision, record = turn.decision, turn.record
    if decision.anomaly is not None:
        _emit_cycle(core, events.cycle, record)
        events.anomaly.emit(decision.anomaly)
        raise decision.anomaly
    if decision.unknown is not None:
        _emit_cycle(core, events.cycle, record)
        if decision.unknown.cycles == 1:
            if events.unknown:
                events.unknown.emit(decision.unknown)
            else:
                _logger.warning("%s", decision.unknown.message)
        settings.sleep(settings.poll)
        return None
    current = decision.current
    assert current is not None  # confirmed: one candidate
    state = cast("State", core.states[current])
    if core.reobserve_enabled(current):
        runtime = core.runtime_snapshot(run, current, expected=run.cycle_expected)
        result = _detect(state, world, ctx, runtime, record, current)
        if not core.record_detection(current, result):
            # The world changed between observation and action: never
            # act on a stale state, consume no budget, and restart
            # observing at once.
            if record is not None:
                record.outcome = "aborted"
            _emit_cycle(core, events.cycle, record)
            return None
    core.act_guard(run, current)
    runtime = core.runtime_snapshot(run, current, expected=run.cycle_expected)
    started = _clock(record)
    try:
        with runtime_scope(runtime):
            outcome = state.act(world, ctx)
    finally:
        if record is not None:
            record.act_ms = (time.perf_counter() - started) * 1000
    if record is not None:
        record.outcome = outcome_label(outcome)
    ending = core.act_decision(run, current, outcome)
    _emit_cycle(core, events.cycle, record)
    if isinstance(ending, Paused):
        if any(events.handoff.emit(ending)):
            core.handoff_resolved(run)
            return None
        return core.pause(ending)
    if ending is not None:
        return ending
    settings.sleep(settings.poll)
    return None


async def run_cycles_async(
    core: Core,
    events: Events,
    world: Any,
    ctx: Any,
    run: RunState,
    settings: RunSettings,
) -> RunResult | None:
    """Async twin of :func:`run_cycles`, awaiting each call into user code."""
    try:
        while True:
            turn, run.pending = run.pending, None
            record = None if turn is None else turn.record
            try:
                if turn is None:
                    _check_cycles(run, settings)
                    run.cycles += 1
                    record = _new_record(run, events)
                    turn = await _observe_async(
                        core, events, world, ctx, run, settings, record
                    )
                    if isinstance(turn, Finished):
                        return turn
                    if _stops(settings, turn):
                        core.hold(run, turn)
                        return None
                result = await _rest_of_turn_async(
                    core, events, world, ctx, run, settings, turn
                )
            except BaseException:
                # Anomaly, a raising action or callback, a stop check
                # that raised: the cycle still reports, once, before
                # the failure ends the execution. An already emitted
                # record is not repeated.
                await _emit_cycle_async(core, events.cycle, record)
                raise
            if result is not None:
                return result
    except BaseException as exc:
        core.fail(exc)
        raise


async def _observe_async(
    core: Core,
    events: Events,
    world: Any,
    ctx: Any,
    run: RunState,
    settings: RunSettings,
    record: CycleRecord | None,
) -> Turn | Finished:
    """Async twin of :func:`_observe`."""
    matched = await matched_states_async(core, world, ctx, run, record)
    _note_matched(core, record, matched)
    decision = core.observation(run, matched)
    if record is not None:
        record.observed = decision.current
    await _emit_observation_async(core, events.observe, run, decision.candidates)
    finished = _confirm(core, run, settings, decision)
    if finished is not None:
        await _emit_cycle_async(core, events.cycle, record)
        return finished
    return Turn(record, decision)


async def _rest_of_turn_async(
    core: Core,
    events: Events,
    world: Any,
    ctx: Any,
    run: RunState,
    settings: RunSettings,
    turn: Turn,
) -> RunResult | None:
    """Async twin of :func:`_rest_of_turn`."""
    decision, record = turn.decision, turn.record
    if decision.anomaly is not None:
        await _emit_cycle_async(core, events.cycle, record)
        await events.anomaly.emit_async(decision.anomaly)
        raise decision.anomaly
    if decision.unknown is not None:
        await _emit_cycle_async(core, events.cycle, record)
        if decision.unknown.cycles == 1:
            if events.unknown:
                await events.unknown.emit_async(decision.unknown)
            else:
                _logger.warning("%s", decision.unknown.message)
        await settings.sleep(settings.poll)
        return None
    current = decision.current
    assert current is not None  # confirmed: one candidate
    state = cast("AsyncState", core.states[current])
    if core.reobserve_enabled(current):
        runtime = core.runtime_snapshot(run, current, expected=run.cycle_expected)
        result = await _detect_async(state, world, ctx, runtime, record, current)
        if not core.record_detection(current, result):
            # The world changed between observation and action: never
            # act on a stale state, consume no budget, and restart
            # observing at once.
            if record is not None:
                record.outcome = "aborted"
            await _emit_cycle_async(core, events.cycle, record)
            return None
    core.act_guard(run, current)
    runtime = core.runtime_snapshot(run, current, expected=run.cycle_expected)
    started = _clock(record)
    try:
        with runtime_scope(runtime):
            outcome = await state.act(world, ctx)
    finally:
        if record is not None:
            record.act_ms = (time.perf_counter() - started) * 1000
    if record is not None:
        record.outcome = outcome_label(outcome)
    ending = core.act_decision(run, current, outcome)
    await _emit_cycle_async(core, events.cycle, record)
    if isinstance(ending, Paused):
        if any(await events.handoff.emit_async(ending)):
            core.handoff_resolved(run)
            return None
        return core.pause(ending)
    if ending is not None:
        return ending
    await settings.sleep(settings.poll)
    return None


def _check_cycles(run: RunState, settings: RunSettings) -> None:
    """Raise ``max_cycles`` before a turn past the cap starts."""
    if settings.max_cycles is not None and run.cycles >= settings.max_cycles:
        raise Anomaly("max_cycles", str(settings.max_cycles))


def _confirm(
    core: Core, run: RunState, settings: RunSettings, decision: ObservationDecision
) -> Finished | None:
    """Enter a confirmed state and check stop and final before acting."""
    if decision.anomaly is not None or decision.unknown is not None:
        return None
    current = decision.current
    assert current is not None  # confirmed: one candidate
    core.observe_decision(run, current)
    return core.pre_act(current, settings.should_stop)


def _stops(settings: RunSettings, turn: Turn) -> bool:
    """Whether a stepping call stops after this observation.

    It stops before the action of a confirmed state, and with
    ``every_observation`` also before an unknown turn rests or an
    anomaly raises.
    """
    decision = turn.decision
    confirmed = decision.anomaly is None and decision.unknown is None
    return settings.step and (confirmed or settings.every_observation)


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
    observe: Subscribers,
    run: RunState,
    candidates: tuple[StateName, ...],
) -> None:
    """Hand one observation to the subscribers, pre-act.

    Every observation reports, confirmed, unknown, or ambiguous:
    the surviving candidates say which, and the evidence and near
    misses travel either way. Only when someone subscribed to
    ``on_observe`` is anything copied or built. A strict subscriber
    that raises ends the run before the action, so the action never
    runs on a cycle whose observation could not be reported.
    """
    if observe:
        observe.emit(_observation(core, run, candidates))


async def _emit_observation_async(
    core: Core,
    observe: Subscribers,
    run: RunState,
    candidates: tuple[StateName, ...],
) -> None:
    """Async twin of :func:`_emit_observation`."""
    if observe:
        await observe.emit_async(_observation(core, run, candidates))


def _emit_cycle(
    core: Core,
    cycle: Subscribers,
    record: CycleRecord | None,
) -> None:
    """Hand one finished cycle to the subscribers, exactly once.

    Marked emitted before the call, so a strict subscriber that
    raises is never retried: it ends the run, loudly, instead of a
    journal silently missing cycles. An execution that ends this way
    never continues, like any other failure inside the loop.
    """
    if not cycle or record is None or record.emitted:
        return
    record.emitted = True
    cycle.emit(record.build(core.name))


async def _emit_cycle_async(
    core: Core,
    cycle: Subscribers,
    record: CycleRecord | None,
) -> None:
    """Async twin of :func:`_emit_cycle`."""
    if not cycle or record is None or record.emitted:
        return
    record.emitted = True
    await cycle.emit_async(record.build(core.name))


def _new_record(run: RunState, events: Events) -> CycleRecord | None:
    """A record for this turn when an ``on_cycle`` subscriber will receive it."""
    if not events.cycle:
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
    """The observation handed to the ``on_observe`` subscribers."""
    return Observation(
        machine=core.name,
        cycle=run.cycles,
        candidates=candidates,
        evidence={name: dict(checks) for name, checks in core.evidence.items()},
        expected=run.expected,
        near_misses=core.near_misses(),
    )
