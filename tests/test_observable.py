"""Machines expose registered, topic-specific observers."""

import asyncio
import threading
import time
from typing import Any

import pytest

from expect_observe import (
    Anomaly,
    AsyncMachine,
    AsyncState,
    Cycle,
    Done,
    Expect,
    Finished,
    InvalidObserverOptions,
    Machine,
    Observation,
    ObserverError,
    Paused,
    State,
    get_runtime,
)


class SyncForm(State):
    name = "form"
    transitions = {"sent": "submit"}

    def detect(self, world: dict[str, str]) -> bool:
        return world["stage"] == "form"

    def act(self, world: dict[str, str], ctx: dict[str, Any]) -> Expect:
        world["stage"] = "sent"
        return Expect("sent")


class SyncSent(State):
    name = "sent"
    final = True

    def detect(self, world: dict[str, str]) -> bool:
        return world["stage"] == "sent"


class AsyncForm(AsyncState):
    name = "form"
    transitions = {"sent": "submit"}

    async def detect(self, world: dict[str, str]) -> bool:
        return world["stage"] == "form"

    async def act(self, world: dict[str, str], ctx: dict[str, Any]) -> Expect:
        world["stage"] = "sent"
        return Expect("sent")


class AsyncSent(AsyncState):
    name = "sent"
    final = True

    async def detect(self, world: dict[str, str]) -> bool:
        return world["stage"] == "sent"


def test_sync_observe_can_register_first_cycle_observer_for_current_cycle() -> None:
    machine = Machine("demo", states=[SyncForm(), SyncSent()])
    cycle_seen: list[str] = []
    unsubscribe: list[Any] = []

    def on_observe(_observation) -> None:
        if not unsubscribe:
            unsubscribe.append(
                machine.on_cycle(
                    lambda cycle: cycle_seen.append(cycle.observed or ""), wait=True
                )
            )

    machine.on_observe(on_observe, wait=True)
    result = machine.run({"stage": "form"}, {}, poll=0)
    assert isinstance(result, Finished)
    assert cycle_seen == ["form", "sent"]


def test_async_observe_can_register_first_cycle_observer_for_current_cycle() -> None:
    machine = AsyncMachine("demo", states=[AsyncForm(), AsyncSent()])
    cycle_seen: list[str] = []
    unsubscribe: list[Any] = []

    async def on_observe(_observation) -> None:
        if not unsubscribe:

            async def on_cycle(cycle) -> None:
                cycle_seen.append(cycle.observed or "")

            unsubscribe.append(machine.on_cycle(on_cycle, wait=True))

    async def subscribe() -> Any:
        machine.on_observe(on_observe, wait=True)
        return await machine.run({"stage": "form"}, {}, poll=0)

    result = asyncio.run(subscribe())
    assert isinstance(result, Finished)
    assert cycle_seen == ["form", "sent"]


def test_sync_observers_run_in_order_and_persist_across_resume() -> None:
    class Gate(State):
        name = "gate"
        handoff = True
        need = "approval"
        transitions = {"sent": "approved"}

        def detect(self, world: dict[str, str]) -> bool:
            return world["stage"] == "gate"

        def act(self, world: dict[str, str], ctx: dict[str, Any]):
            if ctx.get("approved"):
                world["stage"] = "sent"
                return Expect("sent")
            return Done()

    events: list[str] = []
    terminal: list[object] = []
    machine = Machine("demo", states=[Gate(), SyncSent()])

    machine.on_observe(
        lambda observation: events.append(f"observe:{observation.observed}"),
        wait=True,
    )
    machine.on_cycle(lambda cycle: events.append(f"cycle:{cycle.observed}"), wait=True)

    def terminal_observer(result) -> None:
        terminal.append(result)
        events.append("terminal")

    machine.on_terminal(terminal_observer, wait=True)

    paused = machine.run({"stage": "gate"}, {}, poll=0)
    assert isinstance(paused, Paused)
    assert terminal == [paused]
    ctx = {"approved": True}
    finished = machine.resume({"stage": "gate"}, ctx, poll=0)
    assert isinstance(finished, Finished)
    assert terminal[-1] is finished
    assert events[:4] == ["observe:gate", "cycle:gate", "terminal", "observe:gate"]


def test_sync_unsubscribe_is_idempotent_and_snapshot() -> None:
    machine = Machine("demo", states=[SyncForm(), SyncSent()])
    calls: list[str] = []

    def mutating(_cycle) -> None:
        unsubscribe_second()
        calls.append("mutating")

    machine.on_cycle(mutating, wait=True)
    unsubscribe_first = machine.on_cycle(
        lambda _cycle: calls.append("first"), wait=True
    )
    unsubscribe_second = machine.on_cycle(
        lambda _cycle: calls.append("second"), wait=True
    )
    machine.run({"stage": "form"}, {}, poll=0)
    unsubscribe_first()
    unsubscribe_first()

    assert calls[:3] == ["mutating", "first", "second"]


@pytest.mark.parametrize(
    "topic", ["observe", "cycle", "unknown", "anomaly", "terminal"]
)
def test_registration_validation(topic: str) -> None:
    machine = Machine("demo", states=[SyncForm(), SyncSent()])
    register = getattr(machine, f"on_{topic}")
    with pytest.raises(TypeError):
        register(None)
    with pytest.raises(InvalidObserverOptions):
        register(lambda *_args: None, suppress=1)


def test_invalid_observer_options_do_not_register_observer() -> None:
    machine = Machine("demo", states=[SyncForm(), SyncSent()])
    calls: list[Cycle] = []
    with pytest.raises(InvalidObserverOptions):
        machine.on_cycle(calls.append, wait=False, suppress=False)

    machine.run({"stage": "form"}, {}, poll=0)
    assert calls == []


def test_suppressed_and_unsuppressed_observer_errors() -> None:
    machine = Machine("demo", states=[SyncForm(), SyncSent()])
    calls: list[str] = []

    def fail_suppressed(_cycle) -> None:
        calls.append("suppressed")
        raise RuntimeError("hidden")

    def unsuppressed_one(_cycle) -> None:
        calls.append("one")
        raise LookupError("one")

    def unsuppressed_two(_cycle) -> None:
        calls.append("two")
        raise ValueError("two")

    machine.on_cycle(fail_suppressed, wait=True)
    machine.on_cycle(unsuppressed_one, wait=True, suppress=False)
    machine.on_cycle(unsuppressed_two, wait=True, suppress=False)
    with pytest.raises(ObserverError) as raised:
        machine.run({"stage": "form"}, {}, poll=0)

    assert calls == ["suppressed", "one", "two"]
    assert isinstance(raised.value.__cause__, ExceptionGroup)
    assert [type(error) for error in raised.value.__cause__.exceptions] == [
        LookupError,
        ValueError,
    ]
    assert calls == ["suppressed", "one", "two"]


def test_suppressed_waited_and_fire_and_forget_errors_are_recorded() -> None:
    machine = Machine("demo", states=[SyncForm(), SyncSent()])

    def fail(_event) -> None:
        raise RuntimeError("suppressed")

    machine.on_cycle(fail, wait=True)
    machine.on_cycle(fail)
    machine.run({"stage": "form"}, {}, poll=0)

    assert [str(error) for error in machine.suppressed_observer_errors] == [
        "suppressed",
        "suppressed",
        "suppressed",
        "suppressed",
    ]


def test_single_unsuppressed_error_is_group_of_one_and_anomaly_topic() -> None:
    machine = Machine("demo", states=[SyncSent()], unknown_grace_cycles=0)
    seen: list[Anomaly] = []

    def boom(anomaly: Anomaly) -> None:
        seen.append(anomaly)
        raise LookupError("bad watcher")

    machine.on_anomaly(boom, wait=True, suppress=False)
    with pytest.raises(ObserverError) as raised:
        machine.run({"stage": "nowhere"}, {}, poll=0)

    assert seen and seen[0].kind == "unknown"
    assert isinstance(raised.value.__cause__, ExceptionGroup)
    assert len(raised.value.__cause__.exceptions) == 1
    assert isinstance(raised.value.__cause__.exceptions[0], LookupError)


def test_removed_run_callbacks_are_plain_type_errors() -> None:
    machine = Machine("demo", states=[SyncForm(), SyncSent()])
    for name in ("on_observe", "on_cycle", "on_unknown", "anomaly", "handoff"):
        kwarg = (
            name
            if name in {"on_observe", "on_cycle", "on_unknown", "handoff"}
            else f"on_{name}"
        )
        kwargs: dict[str, Any] = {kwarg: lambda *_args: None}
        with pytest.raises(TypeError):
            machine.run({"stage": "form"}, {}, poll=0, **kwargs)


def test_async_observers_are_awaited_sequentially() -> None:
    machine = AsyncMachine("demo", states=[AsyncForm(), AsyncSent()])
    calls: list[str] = []
    active = 0
    peak = 0

    async def first(_observation) -> None:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        calls.append("one")
        await asyncio.sleep(0)
        active -= 1

    async def second(_observation) -> None:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        calls.append("two")
        await asyncio.sleep(0)
        active -= 1

    machine.on_observe(first, wait=True)
    machine.on_observe(second, wait=True)
    result = asyncio.run(machine.run({"stage": "form"}, {}, poll=0))
    assert isinstance(result, Finished)
    assert peak == 1
    assert calls.count("one") == 2
    assert calls.count("two") == 2


def test_async_unsuppressed_observers_are_collected() -> None:
    machine = AsyncMachine("demo", states=[AsyncForm(), AsyncSent()])

    async def first(_cycle) -> None:
        raise LookupError("one")

    async def second(_cycle) -> None:
        raise ValueError("two")

    machine.on_cycle(first, wait=True, suppress=False)
    machine.on_cycle(second, wait=True, suppress=False)
    with pytest.raises(ObserverError) as raised:
        asyncio.run(machine.run({"stage": "form"}, {}, poll=0))
    assert isinstance(raised.value.__cause__, ExceptionGroup)
    assert [type(error) for error in raised.value.__cause__.exceptions] == [
        LookupError,
        ValueError,
    ]


def test_duplicate_callable_has_two_registrations_and_one_unsubscribe() -> None:
    machine = Machine("demo", states=[SyncForm(), SyncSent()])
    calls: list[str] = []

    def observer(_cycle) -> None:
        calls.append("observer")

    first = machine.on_cycle(observer)
    second = machine.on_cycle(observer)
    first()
    machine.run({"stage": "form"}, {}, poll=0)
    assert calls == ["observer", "observer"]
    second()


def test_emission_snapshot_for_subscribe_and_unsubscribe() -> None:
    machine = Machine("demo", states=[SyncForm(), SyncSent()])
    calls: list[str] = []
    unsubscribe_later: list[Any] = []

    def mutator(_cycle) -> None:
        calls.append("mutator")
        unsubscribe_later[0]()

        def later(_cycle) -> None:
            calls.append("later")

        machine.on_cycle(later)

    machine.on_cycle(mutator, wait=True)
    unsubscribe_later.append(
        machine.on_cycle(lambda _cycle: calls.append("later-old"), wait=True)
    )
    machine.run({"stage": "form"}, {}, poll=0)

    assert calls[:4] == ["mutator", "later-old", "mutator", "later"]


def test_base_exception_is_not_suppressed_or_collected() -> None:
    machine = Machine("demo", states=[SyncForm(), SyncSent()])
    ran_later = False

    def base(_cycle) -> None:
        raise KeyboardInterrupt("stop")

    def later(_cycle) -> None:
        nonlocal ran_later
        ran_later = True

    machine.on_cycle(base, wait=True)
    machine.on_cycle(later, wait=True)
    with pytest.raises(KeyboardInterrupt, match="stop"):
        machine.run({"stage": "form"}, {}, poll=0)
    assert not ran_later


def test_sync_fire_and_forget_does_not_block_cycles_and_captures_runtime() -> None:
    machine = Machine("demo", states=[SyncForm(), SyncSent()])
    entered = threading.Event()
    release = threading.Event()
    progressed = threading.Event()
    observations: list[tuple[str | None, int]] = []
    world = {"stage": "form"}

    def observe(event: Observation) -> None:
        runtime = get_runtime()
        observations.append((runtime.state, runtime.cycle))
        if event.cycle == 1:
            entered.set()
            assert release.wait(timeout=2)

    def release_when_progressed() -> None:
        assert entered.wait(timeout=2)
        deadline = time.monotonic() + 2
        while world["stage"] != "sent" and time.monotonic() < deadline:
            time.sleep(0.001)
        progressed.set()
        release.set()

    releaser = threading.Thread(target=release_when_progressed)
    releaser.start()
    machine.on_observe(observe)
    assert machine.run(world, {}, poll=0) == Finished("sent")
    releaser.join(timeout=2)

    assert progressed.is_set()
    assert observations == [("form", 1), ("sent", 2)]


def test_no_terminal_when_action_or_anomaly_raises() -> None:
    terminals: list[object] = []

    class Boom(State):
        name = "boom"
        transitions = {"end": ""}

        def detect(self, world: dict[str, str]) -> bool:
            return world["stage"] == "boom"

        def act(self, world: dict[str, str], ctx: dict[str, Any]):
            raise RuntimeError("action failed")

    class End(State):
        name = "end"
        final = True

        def detect(self, world: dict[str, str]) -> bool:
            return world["stage"] == "end"

    machine = Machine("demo", states=[Boom(), End()])
    machine.on_terminal(terminals.append, wait=True)
    with pytest.raises(RuntimeError, match="action failed"):
        machine.run({"stage": "boom"}, {}, poll=0)
    assert terminals == []

    machine = Machine("demo", states=[SyncSent()], unknown_grace_cycles=0)
    machine.on_terminal(terminals.append, wait=True)
    with pytest.raises(Anomaly):
        machine.run({"stage": "nowhere"}, {}, poll=0)
    assert terminals == []


def test_paused_terminal_unsuppressed_raises_but_job_remains_resumable() -> None:
    class Gate(State):
        name = "gate"
        handoff = True
        need = "approval"
        transitions = {"sent": "approved"}

        def detect(self, world: dict[str, str]) -> bool:
            return world["stage"] == "gate"

        def act(self, world: dict[str, str], ctx: dict[str, Any]):
            if ctx.get("approved"):
                world["stage"] = "sent"
                return Expect("sent")
            return Done()

    machine = Machine("demo", states=[Gate(), SyncSent()])

    def terminal(_result) -> None:
        raise RuntimeError("terminal failed")

    unsubscribe = machine.on_terminal(terminal, wait=True, suppress=False)
    with pytest.raises(ObserverError):
        machine.run({"stage": "gate"}, {}, poll=0)
    unsubscribe()

    ctx = {"approved": True}
    assert machine.resume({"stage": "gate"}, ctx, poll=0) == Finished("sent")


@pytest.mark.parametrize("topic", ["unknown", "anomaly", "terminal"])
def test_non_reporting_topics_do_not_enable_report_recording(
    topic: str, monkeypatch
) -> None:
    original = time.perf_counter
    calls = 0

    def counting() -> float:
        nonlocal calls
        calls += 1
        return original()

    monkeypatch.setattr(time, "perf_counter", counting)
    machine = Machine("demo", states=[SyncSent()], unknown_grace_cycles=0)
    register = getattr(machine, f"on_{topic}")
    register(lambda *_args: None)

    if topic in {"unknown", "anomaly"}:
        with pytest.raises(Anomaly):
            machine.run({"stage": "nowhere"}, {}, poll=0)
    else:
        assert isinstance(machine.run({"stage": "sent"}, {}, poll=0), Finished)
    assert calls == 0


@pytest.mark.parametrize("method", ["run", "resume"])
def test_removed_callbacks_are_type_errors_on_run_and_resume(method: str) -> None:
    machine = Machine("demo", states=[SyncForm(), SyncSent()])
    call = getattr(machine, method)
    for name in ("on_observe", "on_cycle", "on_unknown", "on_anomaly", "on_handoff"):
        with pytest.raises(TypeError):
            call({"stage": "form"}, {}, poll=0, **{name: lambda *_args: None})


def test_async_observer_validation_and_default_suppression_and_terminal() -> None:
    machine = AsyncMachine("demo", states=[AsyncForm(), AsyncSent()])
    terminal: list[object] = []

    for topic in ("observe", "cycle", "unknown", "anomaly", "terminal"):
        register = getattr(machine, f"on_{topic}")
        with pytest.raises(TypeError):
            register(None)
        with pytest.raises(InvalidObserverOptions):
            register(lambda *_args: None, suppress=1)

    async def suppressed(_event) -> None:
        raise RuntimeError("hidden")

    async def terminal_seen(result) -> None:
        terminal.append(result)

    machine.on_observe(suppressed, wait=True)
    machine.on_terminal(terminal_seen, wait=True)
    result = asyncio.run(machine.run({"stage": "form"}, {}, poll=0))
    assert isinstance(result, Finished)
    assert terminal == [result]


def test_async_base_exception_is_immediate() -> None:
    machine = AsyncMachine("demo", states=[AsyncForm(), AsyncSent()])
    ran_later = False

    async def base(_cycle) -> None:
        raise KeyboardInterrupt("stop")

    async def later(_cycle) -> None:
        nonlocal ran_later
        ran_later = True

    machine.on_cycle(base, wait=True)
    machine.on_cycle(later, wait=True)
    with pytest.raises(KeyboardInterrupt, match="stop"):
        asyncio.run(machine.run({"stage": "form"}, {}, poll=0))
    assert not ran_later


def test_async_terminal_unsuppressed_no_terminal_on_raise_and_resumable() -> None:
    class Gate(AsyncState):
        name = "gate"
        handoff = True
        need = "approval"
        transitions = {"sent": "approved"}

        async def detect(self, world: dict[str, str]) -> bool:
            return world["stage"] == "gate"

        async def act(self, world: dict[str, str], ctx: dict[str, Any]):
            if ctx.get("approved"):
                world["stage"] = "sent"
                return Expect("sent")
            return Done()

    async def main() -> None:
        machine = AsyncMachine("demo", states=[Gate(), AsyncSent()])
        seen: list[object] = []

        async def terminal(_result) -> None:
            seen.append(_result)
            raise RuntimeError("terminal failed")

        unsubscribe = machine.on_terminal(terminal, wait=True, suppress=False)
        with pytest.raises(ObserverError):
            await machine.run({"stage": "gate"}, {}, poll=0)
        assert len(seen) == 1
        assert isinstance(seen[0], Paused)
        unsubscribe()
        ctx = {"approved": True}
        assert isinstance(
            await machine.resume({"stage": "gate"}, ctx, poll=0), Finished
        )

    asyncio.run(main())


@pytest.mark.parametrize("method", ["run", "resume"])
def test_async_removed_callbacks_are_type_errors(method: str) -> None:
    machine = AsyncMachine("demo", states=[AsyncForm(), AsyncSent()])
    call = getattr(machine, method)
    for name in ("on_observe", "on_cycle", "on_unknown", "on_anomaly", "on_handoff"):

        async def callback(*_args):
            return None

        with pytest.raises(TypeError):
            asyncio.run(call({"stage": "form"}, {}, poll=0, **{name: callback}))
