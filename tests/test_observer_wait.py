"""Observer wait, fire-and-forget, and delivery lifecycle contracts."""

import asyncio
import contextvars
import threading
from typing import Any, cast

import pytest

from expect_observe import (
    Anomaly,
    AsyncMachine,
    AsyncState,
    Expect,
    Finished,
    InvalidObserverOptions,
    Machine,
    ObserverError,
    State,
)


class Start(State):
    name = "start"
    transitions = {"done": ""}

    def detect(self, world):
        return world["state"] == "start"

    def act(self, world, ctx):
        world["state"] = "done"
        return Expect("done")


class End(State):
    name = "done"
    final = True

    def detect(self, world):
        return world["state"] == "done"


class AsyncStart(AsyncState):
    name = "start"
    transitions = {"done": ""}

    async def detect(self, world):
        return world["state"] == "start"

    async def act(self, world, ctx):
        world["state"] = "done"
        return Expect("done")


class AsyncEnd(AsyncState):
    name = "done"
    final = True

    async def detect(self, world):
        return world["state"] == "done"


def _sync_machine() -> Machine:
    return Machine("observer-wait", states=[Start(), End()])


def _async_machine() -> AsyncMachine:
    return AsyncMachine("observer-wait", states=[AsyncStart(), AsyncEnd()])


@pytest.mark.parametrize(
    ("wait", "suppress"),
    [(1, True), (True, 1), (False, False)],
)
def test_invalid_sync_observer_options_are_rejected(wait, suppress) -> None:
    with pytest.raises(InvalidObserverOptions):
        _sync_machine().on_observe(lambda _event: None, wait=wait, suppress=suppress)


@pytest.mark.parametrize(
    ("wait", "suppress"),
    [(1, True), (True, 1), (False, False)],
)
def test_invalid_async_observer_options_are_rejected(wait, suppress) -> None:
    async def observer(_event) -> None:
        pass

    with pytest.raises(InvalidObserverOptions):
        _async_machine().on_observe(observer, wait=wait, suppress=suppress)


def _assert_waited_errors_aggregated(
    seen: list[str], error: ObserverError, world: dict[str, str]
) -> None:
    assert seen == ["suppressed", "failure-one", "failure-two"]
    cause = error.__cause__
    assert isinstance(cause, ExceptionGroup)
    assert [type(exc) for exc in cause.exceptions] == [TypeError, LookupError]
    assert world["state"] == "start"


def test_sync_waited_observer_suppression_and_error_aggregation() -> None:
    machine = _sync_machine()
    seen: list[str] = []
    world = {"state": "start"}

    def suppressed(_event) -> None:
        seen.append("suppressed")
        raise ValueError("ignored")

    def failure_one(_event) -> None:
        seen.append("failure-one")
        raise TypeError("first")

    def failure_two(_event) -> None:
        seen.append("failure-two")
        raise LookupError("second")

    machine.on_observe(suppressed, wait=True)
    machine.on_observe(failure_one, wait=True, suppress=False)
    machine.on_observe(failure_two, wait=True, suppress=False)
    with pytest.raises(ObserverError) as raised:
        machine.run(world, {}, poll=0)

    _assert_waited_errors_aggregated(seen, raised.value, world)


def test_async_waited_observer_suppression_and_error_aggregation() -> None:
    machine = _async_machine()
    seen: list[str] = []
    world = {"state": "start"}

    async def suppressed(_event) -> None:
        seen.append("suppressed")
        raise ValueError("ignored")

    async def failure_one(_event) -> None:
        seen.append("failure-one")
        raise TypeError("first")

    async def failure_two(_event) -> None:
        seen.append("failure-two")
        raise LookupError("second")

    machine.on_observe(suppressed, wait=True)
    machine.on_observe(failure_one, wait=True, suppress=False)
    machine.on_observe(failure_two, wait=True, suppress=False)

    async def run() -> None:
        with pytest.raises(ObserverError) as raised:
            await machine.run(world, {}, poll=0)
        _assert_waited_errors_aggregated(seen, raised.value, world)

    asyncio.run(run())


def test_async_fire_and_forget_observers_drain_in_fifo_order() -> None:
    async def scenario() -> None:
        machine = _async_machine()
        entered = asyncio.Event()
        release = asyncio.Event()
        delivered: list[tuple[str, str]] = []
        loop_errors: list[dict[str, Any]] = []
        loop = asyncio.get_running_loop()
        previous_handler = loop.get_exception_handler()
        loop.set_exception_handler(lambda _loop, context: loop_errors.append(context))

        async def blocked(observation) -> None:
            delivered.append(("start", observation.observed))
            if observation.observed == "start":
                entered.set()
                await release.wait()
                delivered.append(("finish", observation.observed))
                raise RuntimeError("suppressed fire-and-forget failure")
            delivered.append(("finish", observation.observed))

        machine.on_observe(blocked, wait=False)
        world = {"state": "start"}
        run = asyncio.create_task(machine.run(world, {}, poll=0))
        try:
            await asyncio.wait_for(entered.wait(), timeout=1)
            # The observer is blocked, but the machine must finish both
            # observation cycles before draining outstanding deliveries.
            for _ in range(20):
                if world["state"] == "done" and not run.done():
                    break
                await asyncio.sleep(0)
            assert world["state"] == "done"
            assert not run.done()
            assert delivered == [("start", "start")]
            release.set()
            assert await asyncio.wait_for(run, timeout=1) == Finished("done")
        finally:
            release.set()
            if not run.done():
                await run
            loop.set_exception_handler(previous_handler)

        assert delivered == [
            ("start", "start"),
            ("finish", "start"),
            ("start", "done"),
            ("finish", "done"),
        ]
        assert loop_errors == []

    asyncio.run(scenario())


def test_async_fire_and_forget_drain_does_not_mask_run_anomaly() -> None:
    async def scenario() -> None:
        class NeverMatches(AsyncState):
            name = "never"
            final = True

            async def detect(self, world):
                return False

        machine = AsyncMachine(
            "anomaly-drain", states=[NeverMatches()], unknown_grace_cycles=0
        )
        drained: list[str] = []

        async def failing_observer(_anomaly) -> None:
            await asyncio.sleep(0)
            drained.append("done")
            raise RuntimeError("suppressed observer failure")

        machine.on_anomaly(failing_observer, wait=False)
        with pytest.raises(Anomaly) as raised:
            await machine.run({}, {}, poll=0)

        assert raised.value.kind == "unknown"
        assert drained == ["done"]

    asyncio.run(scenario())


def test_sync_fire_and_forget_base_exception_surfaces_at_drain() -> None:
    machine = _sync_machine()

    def interrupt(_event) -> None:
        raise KeyboardInterrupt("observer interrupted")

    machine.on_terminal(interrupt)
    with pytest.raises(BaseExceptionGroup) as raised:
        machine.run({"state": "start"}, {}, poll=0)

    assert len(raised.value.exceptions) == 1
    assert isinstance(raised.value.exceptions[0], KeyboardInterrupt)


def test_sync_fire_and_forget_base_exception_does_not_mask_anomaly() -> None:
    class NeverMatches(State):
        name = "never"
        final = True

        def detect(self, world):
            return False

    machine = Machine(
        "sync-anomaly-drain", states=[NeverMatches()], unknown_grace_cycles=0
    )
    delivered: list[str] = []

    def interrupt(_anomaly) -> None:
        delivered.append("started")
        raise SystemExit("observer exited")

    machine.on_anomaly(interrupt)
    with pytest.raises(Anomaly) as raised:
        machine.run({}, {}, poll=0)

    assert raised.value.kind == "unknown"
    assert isinstance(raised.value.__cause__, BaseExceptionGroup)
    assert isinstance(raised.value.__cause__.exceptions[0], BaseExceptionGroup)
    assert isinstance(raised.value.__cause__.exceptions[0].exceptions[0], SystemExit)
    assert delivered == ["started"]


def test_async_fire_and_forget_base_exception_surfaces_at_drain() -> None:
    async def scenario() -> None:
        machine = _async_machine()

        async def interrupt(_event) -> None:
            raise KeyboardInterrupt("observer interrupted")

        machine.on_terminal(interrupt)
        with pytest.raises(BaseExceptionGroup) as raised:
            await machine.run({"state": "start"}, {}, poll=0)

        assert len(raised.value.exceptions) == 1
        assert isinstance(raised.value.exceptions[0], KeyboardInterrupt)

    asyncio.run(scenario())


def test_async_fire_and_forget_base_exception_does_not_mask_anomaly() -> None:
    async def scenario() -> None:
        class NeverMatches(AsyncState):
            name = "never"
            final = True

            async def detect(self, world):
                return False

        machine = AsyncMachine(
            "async-anomaly-drain", states=[NeverMatches()], unknown_grace_cycles=0
        )
        delivered: list[str] = []

        async def interrupt(_anomaly) -> None:
            delivered.append("started")
            raise SystemExit("observer exited")

        machine.on_anomaly(interrupt)
        with pytest.raises(Anomaly) as raised:
            await machine.run({}, {}, poll=0)

        assert raised.value.kind == "unknown"
        assert isinstance(raised.value.__cause__, BaseExceptionGroup)
        assert isinstance(raised.value.__cause__.exceptions[0], BaseExceptionGroup)
        assert isinstance(
            raised.value.__cause__.exceptions[0].exceptions[0], SystemExit
        )
        assert delivered == ["started"]

    asyncio.run(scenario())


def test_sync_fire_and_forget_uses_fifo_worker_and_captures_context() -> None:
    marker = contextvars.ContextVar("observer-marker", default="unset")
    delivered: list[tuple[str, str, int]] = []
    caller_thread = threading.get_ident()

    class ContextStart(Start):
        def act(self, world, ctx):
            world["state"] = "done"
            marker.set("after-action")
            return Expect("done")

    machine = Machine("sync-worker", states=[ContextStart(), End()])
    marker.set("before-action")
    machine.on_observe(
        lambda observation: delivered.append(
            (observation.observed or "unknown", marker.get(), threading.get_ident())
        ),
        wait=False,
    )

    result = machine.run({"state": "start"}, {}, poll=0)

    assert result == Finished("done")
    assert [(state, value) for state, value, _thread in delivered] == [
        ("start", "before-action"),
        ("done", "after-action"),
    ]
    assert all(thread != caller_thread for _state, _value, thread in delivered)
    assert not any(
        thread.name == "expect-observe-observers" and thread.is_alive()
        for thread in threading.enumerate()
    )


def test_sync_waited_observers_do_not_start_worker() -> None:
    worker_name = "expect-observe-observers"
    assert not any(
        thread.name == worker_name and thread.is_alive()
        for thread in threading.enumerate()
    )
    caller_thread = threading.get_ident()
    observed_threads: list[int] = []
    machine = _sync_machine()
    machine.on_observe(
        lambda _event: observed_threads.append(threading.get_ident()),
        wait=True,
    )

    assert machine.run({"state": "start"}, {}, poll=0) == Finished("done")
    assert observed_threads == [caller_thread, caller_thread]
    assert not any(
        thread.name == worker_name and thread.is_alive()
        for thread in threading.enumerate()
    )


def _assert_dashboard_registration_waited(
    registrations: list[tuple[object, dict[str, Any]]], observer: object
) -> None:
    options = next(
        options for registered, options in registrations if registered == observer
    )
    assert options["wait"] is True


def test_sync_dashboard_observers_are_registered_as_waited(monkeypatch) -> None:
    import expect_observe.machine as machine_module
    import expect_observe.watch as watch_module

    class FakeDashboard:
        def on_observe(self, _event) -> None:
            pass

        def on_cycle(self, _event) -> None:
            pass

        def close(self) -> None:
            pass

    dashboard = FakeDashboard()
    monkeypatch.setattr(
        machine_module, "_dashboard_url", lambda _target: "http://local"
    )
    monkeypatch.setattr(
        watch_module, "open_sync_dashboard", lambda _machine, _url: dashboard
    )
    machine = _sync_machine()
    registrations: list[tuple[object, dict[str, Any]]] = []
    original_on_observe = machine.on_observe
    cycle_registrations: list[tuple[object, dict[str, Any]]] = []
    original_on_cycle = machine.on_cycle

    def capture_registration(observer, **options):
        registrations.append((observer, options))
        return original_on_observe(observer, **options)

    def capture_cycle_registration(observer, **options):
        cycle_registrations.append((observer, options))
        return original_on_cycle(observer, **options)

    machine.on_observe = cast("Any", capture_registration)
    machine.on_cycle = cast("Any", capture_cycle_registration)
    assert machine.run({"state": "start"}, {}, poll=0, dashboard=True) == Finished(
        "done"
    )
    _assert_dashboard_registration_waited(registrations, dashboard.on_observe)
    _assert_dashboard_registration_waited(cycle_registrations, dashboard.on_cycle)


def test_sync_dashboard_close_failure_still_drains_observers(monkeypatch) -> None:
    import expect_observe.machine as machine_module
    import expect_observe.watch as watch_module

    delivered = threading.Event()

    class FakeDashboard:
        def on_observe(self, _event) -> None:
            pass

        def on_cycle(self, _event) -> None:
            pass

        def close(self) -> None:
            raise RuntimeError("close failed")

    dashboard = FakeDashboard()
    monkeypatch.setattr(
        machine_module, "_dashboard_url", lambda _target: "http://local"
    )
    monkeypatch.setattr(
        watch_module, "open_sync_dashboard", lambda _machine, _url: dashboard
    )
    machine = _sync_machine()
    machine.on_cycle(lambda _cycle: delivered.set())

    with pytest.raises(RuntimeError, match="close failed"):
        machine.run({"state": "start"}, {}, poll=0, dashboard=True)

    assert delivered.is_set()
    assert not any(
        thread.name == "expect-observe-observers" and thread.is_alive()
        for thread in threading.enumerate()
    )


def test_sync_dashboard_close_failure_does_not_mask_anomaly(monkeypatch) -> None:
    import expect_observe.machine as machine_module
    import expect_observe.watch as watch_module

    delivered = threading.Event()

    class NeverMatches(State):
        name = "never"
        final = True

        def detect(self, world):
            return False

    class FakeDashboard:
        def on_observe(self, _event) -> None:
            pass

        def on_cycle(self, _event) -> None:
            pass

        def close(self) -> None:
            raise RuntimeError("close failed")

    dashboard = FakeDashboard()
    monkeypatch.setattr(
        machine_module, "_dashboard_url", lambda _target: "http://local"
    )
    monkeypatch.setattr(
        watch_module, "open_sync_dashboard", lambda _machine, _url: dashboard
    )
    machine = Machine(
        "dashboard-anomaly-drain",
        states=[NeverMatches()],
        unknown_grace_cycles=0,
    )
    machine.on_cycle(lambda _cycle: delivered.set())

    with pytest.raises(Anomaly) as raised:
        machine.run({}, {}, poll=0, dashboard=True)

    assert raised.value.kind == "unknown"
    assert delivered.is_set()
    assert isinstance(raised.value.__cause__, BaseExceptionGroup)
    assert isinstance(raised.value.__cause__.exceptions[0], RuntimeError)
    assert not any(
        thread.name == "expect-observe-observers" and thread.is_alive()
        for thread in threading.enumerate()
    )


def test_async_dashboard_observers_are_registered_as_waited(monkeypatch) -> None:
    import expect_observe.async_machine as async_machine_module
    import expect_observe.watch as watch_module

    class FakeDashboard:
        async def on_observe(self, _event) -> None:
            pass

        async def on_cycle(self, _event) -> None:
            pass

        async def close(self) -> None:
            pass

    dashboard = FakeDashboard()
    monkeypatch.setattr(
        async_machine_module, "_dashboard_url", lambda _target: "http://local"
    )
    monkeypatch.setattr(
        watch_module, "open_async_dashboard", lambda _machine, _url: dashboard
    )
    machine = _async_machine()
    registrations: list[tuple[object, dict[str, Any]]] = []
    original_on_observe = machine.on_observe
    cycle_registrations: list[tuple[object, dict[str, Any]]] = []
    original_on_cycle = machine.on_cycle

    def capture_registration(observer, **options):
        registrations.append((observer, options))
        return original_on_observe(observer, **options)

    def capture_cycle_registration(observer, **options):
        cycle_registrations.append((observer, options))
        return original_on_cycle(observer, **options)

    machine.on_observe = cast("Any", capture_registration)
    machine.on_cycle = cast("Any", capture_cycle_registration)

    async def run() -> None:
        assert await machine.run(
            {"state": "start"}, {}, poll=0, dashboard=True
        ) == Finished("done")

    asyncio.run(run())
    _assert_dashboard_registration_waited(registrations, dashboard.on_observe)
    _assert_dashboard_registration_waited(cycle_registrations, dashboard.on_cycle)
