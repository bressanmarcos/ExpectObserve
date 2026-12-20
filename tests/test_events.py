"""Machines are observable: on_* subscribe, return unsubscribe, and suppress."""

import asyncio
import logging
from typing import Any, cast

import pytest

from expect_observe import (
    Anomaly,
    AsyncMachine,
    AsyncState,
    CallbackFailed,
    Cycle,
    Done,
    Expect,
    Finished,
    Machine,
    Observation,
    Paused,
    RunResult,
    State,
)


class Form(State):
    name = "form"
    transitions = {"sent": ""}

    def detect(self, world):
        return world["stage"] == "form"

    def act(self, world, ctx):
        world["stage"] = "sent"
        return Expect("sent")


class Sent(State):
    name = "sent"
    final = True

    def detect(self, world):
        return world["stage"] == "sent"


class Gate(State):
    name = "gate"
    handoff = True
    need = "approval"
    transitions = {"sent": ""}

    def detect(self, world):
        return world["stage"] == "gate"

    def act(self, world, ctx):
        if not ctx.get("approved"):
            return Done()
        world["stage"] = "sent"
        return Expect("sent")


class Blind(State):
    name = "blind"
    final = True

    def detect(self, world):
        return False


class AsyncForm(AsyncState):
    name = "form"
    transitions = {"sent": ""}

    async def detect(self, world):
        return world["stage"] == "form"

    async def act(self, world, ctx):
        world["stage"] = "sent"
        return Expect("sent")


class AsyncSent(AsyncState):
    name = "sent"
    final = True

    async def detect(self, world):
        return world["stage"] == "sent"


def make_machine() -> Machine:
    return Machine("demo", states=[Form(), Sent()])


def test_a_suppressed_failure_is_logged_and_the_run_goes_on(caplog) -> None:
    seen: list[str | None] = []

    def broken(_cycle: Cycle) -> None:
        raise RuntimeError("journal down")

    machine = make_machine()
    machine.on_cycle(broken)
    machine.on_cycle(lambda cycle: seen.append(cycle.observed))
    with caplog.at_level(logging.WARNING, logger="expect_observe"):
        result = machine.run({"stage": "form"}, {}, poll=0)

    assert result == Finished("sent")
    assert seen == ["form", "sent"]
    assert "an on_cycle callback raised" in caplog.text
    assert "journal down" in caplog.text


def test_strict_failures_run_every_subscriber_then_raise_together() -> None:
    calls: list[str] = []

    def first(_observation: Observation) -> None:
        calls.append("first")
        raise RuntimeError("first")

    def quiet(_observation: Observation) -> None:
        calls.append("quiet")
        raise KeyError("quiet")

    def second(_observation: Observation) -> None:
        calls.append("second")
        raise ValueError("second")

    world = {"stage": "form"}
    machine = make_machine()
    machine.on_observe(first, suppress=False)
    machine.on_observe(quiet)
    machine.on_observe(second, suppress=False)
    with pytest.raises(CallbackFailed) as failed:
        machine.run(world, {}, poll=0)

    assert calls == ["first", "quiet", "second"]
    assert isinstance(failed.value, ExceptionGroup)
    assert [type(exc) for exc in failed.value.exceptions] == [
        RuntimeError,
        ValueError,
    ]
    assert world == {"stage": "form"}


def test_a_split_group_keeps_its_type() -> None:
    group = CallbackFailed("on_cycle callback failed", [RuntimeError(), KeyError()])
    matched, rest = group.split(RuntimeError)
    assert isinstance(matched, CallbackFailed)
    assert isinstance(rest, CallbackFailed)


def test_unsubscribe_removes_only_that_registration() -> None:
    seen: list[int] = []

    def note(cycle: Cycle) -> None:
        seen.append(cycle.cycle)

    machine = Machine("demo", states=[Gate(), Sent()])
    stop = machine.on_cycle(note)
    machine.on_cycle(note)
    world = {"stage": "gate"}
    ctx = {"approved": False}
    assert isinstance(machine.run(world, ctx, poll=0), Paused)
    assert seen == [1, 1]

    stop()
    stop()
    ctx["approved"] = True
    assert machine.resume(world, ctx, poll=0) == Finished("sent")
    assert seen == [1, 1, 1, 2]


def test_any_handoff_subscriber_returning_true_resolves_the_pause() -> None:
    ctx = {"approved": False}

    def approve(_paused: Paused) -> bool:
        ctx["approved"] = True
        return True

    machine = Machine("demo", states=[Gate(), Sent()])
    machine.on_handoff(lambda paused: False)
    machine.on_handoff(approve)
    assert machine.run({"stage": "gate"}, ctx, poll=0) == Finished("sent")


def test_a_suppressed_handoff_failure_leaves_the_execution_paused() -> None:
    def broken(_paused: Paused) -> bool:
        raise RuntimeError("chat down")

    machine = Machine("demo", states=[Gate(), Sent()])
    machine.on_handoff(broken)
    assert machine.run({"stage": "gate"}, {}, poll=0) == Paused("gate", "approval")


def test_anomaly_and_unknown_subscribers_see_the_episode(caplog) -> None:
    unknown: list[int] = []
    anomalies: list[str] = []
    machine = Machine("demo", states=[Blind()], unknown_grace_cycles=1)
    machine.on_unknown(lambda episode: unknown.append(episode.cycles))
    machine.on_anomaly(lambda anomaly: anomalies.append(anomaly.kind))
    with (
        caplog.at_level(logging.WARNING, logger="expect_observe"),
        pytest.raises(Anomaly),
    ):
        machine.run({}, {}, poll=0)

    assert unknown == [1]
    assert anomalies == ["unknown"]
    assert caplog.text == ""


def test_a_callback_must_be_callable() -> None:
    with pytest.raises(TypeError, match="on_cycle"):
        make_machine().on_cycle(cast("Any", None))


def test_async_suppressing_subscribers_run_concurrently() -> None:
    async def main() -> RunResult:
        other_started = asyncio.Event()
        both: list[str] = []

        async def waits(_observation: Observation) -> None:
            await asyncio.wait_for(other_started.wait(), timeout=1)
            both.append("waits")

        async def starts(_observation: Observation) -> None:
            other_started.set()
            both.append("starts")

        machine = AsyncMachine("demo", states=[AsyncForm(), AsyncSent()])
        machine.on_observe(waits)
        machine.on_observe(starts)
        result = await machine.run({"stage": "form"}, {}, poll=0)
        assert both[:2] == ["starts", "waits"]
        return result

    assert asyncio.run(main()) == Finished("sent")


def test_async_strict_subscribers_run_concurrently_and_raise_together() -> None:
    async def main() -> None:
        order: list[str] = []

        def strict(name: str):
            async def callback(_cycle: Cycle) -> None:
                order.append(f"{name} start")
                await asyncio.sleep(0)
                order.append(f"{name} end")
                raise RuntimeError(name)

            return callback

        machine = AsyncMachine("demo", states=[AsyncForm(), AsyncSent()])
        machine.on_cycle(strict("a"), suppress=False)
        machine.on_cycle(strict("b"), suppress=False)
        with pytest.raises(CallbackFailed) as failed:
            await machine.run({"stage": "form"}, {}, poll=0)

        assert order == ["a start", "b start", "a end", "b end"]
        assert [str(exc) for exc in failed.value.exceptions] == ["a", "b"]

    asyncio.run(main())
