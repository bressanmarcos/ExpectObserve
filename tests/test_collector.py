"""Existing callbacks dispatch through the private collector."""

import asyncio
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
    Machine,
    Observation,
    Paused,
    State,
    UnknownState,
)


class Form(State):
    name = "form"
    transitions = {"gate": ""}

    def detect(self, world):
        return world["stage"] == "form"

    def act(self, world, ctx):
        world["stage"] = "lost"
        return Expect("gate")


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


class Sent(State):
    name = "sent"
    final = True

    def detect(self, world):
        return world["stage"] == "sent"


class AsyncForm(AsyncState):
    name = "form"
    transitions = {"gate": ""}

    async def detect(self, world):
        return world["stage"] == "form"

    async def act(self, world, ctx):
        world["stage"] = "lost"
        return Expect("gate")


class AsyncGate(AsyncState):
    name = "gate"
    handoff = True
    need = "approval"
    transitions = {"sent": ""}

    async def detect(self, world):
        return world["stage"] == "gate"

    async def act(self, world, ctx):
        if not ctx.get("approved"):
            return Done()
        world["stage"] = "sent"
        return Expect("sent")


class AsyncSent(AsyncState):
    name = "sent"
    final = True

    async def detect(self, world):
        return world["stage"] == "sent"


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_callbacks_keep_order_and_payloads_across_resume(kind) -> None:
    events: list[tuple[str, Any]] = []
    world = {"stage": "form"}
    ctx: dict[str, Any] = {}

    def on_observe(observation: Observation) -> None:
        events.append(("observe", observation))

    def on_cycle(cycle: Cycle) -> None:
        events.append(("cycle", cycle))

    def on_unknown(unknown: UnknownState) -> None:
        events.append(("unknown", unknown))

    def on_handoff(paused: Paused) -> bool:
        events.append(("handoff", paused))
        return False

    async def on_observe_async(observation: Observation) -> None:
        on_observe(observation)

    async def on_cycle_async(cycle: Cycle) -> None:
        on_cycle(cycle)

    async def on_unknown_async(unknown: UnknownState) -> None:
        on_unknown(unknown)

    async def on_handoff_async(paused: Paused) -> bool:
        return on_handoff(paused)

    if kind == "sync":
        sleeps = 0

        def sleep(_seconds: float) -> None:
            nonlocal sleeps
            if world["stage"] == "lost" and sleeps:
                world["stage"] = "gate"
            sleeps += 1

        machine = Machine(
            "demo",
            states=[Form(), Gate(), Sent()],
            unknown_grace_cycles=3,
        )
        paused = machine.run(
            world,
            ctx,
            poll=0,
            sleep=sleep,
            on_observe=on_observe,
            on_cycle=on_cycle,
            on_unknown=on_unknown,
            on_handoff=on_handoff,
        )
    else:
        sleeps = 0

        async def sleep(_seconds: float) -> None:
            nonlocal sleeps
            if world["stage"] == "lost" and sleeps:
                world["stage"] = "gate"
            sleeps += 1

        machine = AsyncMachine(
            "demo",
            states=[AsyncForm(), AsyncGate(), AsyncSent()],
            unknown_grace_cycles=3,
        )
        paused = asyncio.run(
            machine.run(
                world,
                ctx,
                poll=0,
                sleep=sleep,
                on_observe=on_observe_async,
                on_cycle=on_cycle_async,
                on_unknown=on_unknown_async,
                on_handoff=on_handoff_async,
            )
        )

    assert isinstance(paused, Paused)
    assert (paused.state, paused.need) == ("gate", "approval")
    assert len(paused.unknown_episodes) == 1
    assert [
        (topic, getattr(event, "observed", getattr(event, "state", None)))
        for topic, event in events
    ] == [
        ("observe", "form"),
        ("cycle", "form"),
        ("observe", None),
        ("cycle", None),
        ("unknown", None),
        ("observe", "gate"),
        ("cycle", "gate"),
        ("handoff", "gate"),
    ]
    assert [event.cycle for topic, event in events if topic == "observe"] == [
        1,
        2,
        3,
    ]
    assert [event.cycle for topic, event in events if topic == "cycle"] == [1, 2, 3]
    unknown = next(event for topic, event in events if topic == "unknown")
    assert unknown.cycles == 1
    assert unknown.grace_cycles == 3
    assert [event.outcome for topic, event in events if topic == "cycle"] == [
        "expect:gate",
        None,
        "done",
    ]

    ctx["approved"] = True
    if isinstance(machine, Machine):
        result = machine.resume(
            world,
            ctx,
            poll=0,
            on_observe=on_observe,
            on_cycle=on_cycle,
        )
    else:
        result = asyncio.run(
            machine.resume(
                world,
                ctx,
                poll=0,
                on_observe=on_observe_async,
                on_cycle=on_cycle_async,
            )
        )
    assert isinstance(result, Finished)
    assert result.state == "sent"
    assert len(result.unknown_episodes) == 1
    assert [
        (topic, getattr(event, "observed", None)) for topic, event in events[8:]
    ] == [
        ("observe", "gate"),
        ("cycle", "gate"),
        ("observe", "sent"),
        ("cycle", "sent"),
    ]
    assert [event.cycle for topic, event in events if topic == "cycle"] == [
        1,
        2,
        3,
        1,
        2,
    ]
    assert [event.outcome for topic, event in events if topic == "cycle"][-2:] == [
        "expect:sent",
        None,
    ]


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_anomaly_callback_follows_observation_and_cycle(kind) -> None:
    events: list[tuple[str, Any]] = []

    class Left(State):
        name = "left"
        final = True

        def detect(self, world):
            return True

    class Right(State):
        name = "right"
        final = True

        def detect(self, world):
            return True

    class AsyncLeft(AsyncState):
        name = "left"
        final = True

        async def detect(self, world):
            return True

    class AsyncRight(AsyncState):
        name = "right"
        final = True

        async def detect(self, world):
            return True

    def on_observe(observation: Observation) -> None:
        events.append(("observe", observation))

    def on_cycle(cycle: Cycle) -> None:
        events.append(("cycle", cycle))

    def on_anomaly(anomaly: Anomaly) -> None:
        events.append(("anomaly", anomaly))

    if kind == "sync":
        machine = Machine("demo", states=[Left(), Right()])
        with pytest.raises(Anomaly) as raised:
            machine.run(
                {},
                {},
                poll=0,
                on_observe=on_observe,
                on_cycle=on_cycle,
                on_anomaly=on_anomaly,
            )
    else:

        async def on_observe_async(observation: Observation) -> None:
            on_observe(observation)

        async def on_cycle_async(cycle: Cycle) -> None:
            on_cycle(cycle)

        machine = AsyncMachine("demo", states=[AsyncLeft(), AsyncRight()])
        with pytest.raises(Anomaly) as raised:
            asyncio.run(
                machine.run(
                    {},
                    {},
                    poll=0,
                    on_observe=on_observe_async,
                    on_cycle=on_cycle_async,
                    on_anomaly=on_anomaly,
                )
            )

    assert raised.value.kind == "ambiguous"
    assert [topic for topic, _event in events] == ["observe", "cycle", "anomaly"]
    observation = events[0][1]
    cycle = events[1][1]
    assert observation.kind == "ambiguous"
    assert observation.candidates == ("left", "right")
    assert cycle.candidates == ("left", "right")
    assert events[2][1] is raised.value


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_raising_observation_callback_keeps_propagation_point(kind) -> None:
    events: list[str] = []

    def on_cycle(_cycle: Cycle) -> None:
        events.append("cycle")

    if kind == "sync":

        def on_observe(_observation: Observation) -> None:
            events.append("observe")
            raise RuntimeError("observer failed")

        machine = Machine("demo", states=[Form(), Gate(), Sent()])
        with pytest.raises(RuntimeError, match="observer failed"):
            machine.run(
                {"stage": "form"},
                {},
                poll=0,
                on_observe=on_observe,
                on_cycle=on_cycle,
            )
    else:

        async def on_observe(_observation: Observation) -> None:
            events.append("observe")
            raise RuntimeError("observer failed")

        async def on_cycle_async(_cycle: Cycle) -> None:
            on_cycle(_cycle)

        machine = AsyncMachine("demo", states=[AsyncForm(), AsyncGate(), AsyncSent()])
        with pytest.raises(RuntimeError, match="observer failed"):
            asyncio.run(
                machine.run(
                    {"stage": "form"},
                    {},
                    poll=0,
                    on_observe=on_observe,
                    on_cycle=on_cycle_async,
                )
            )
    assert events == ["observe", "cycle"]
