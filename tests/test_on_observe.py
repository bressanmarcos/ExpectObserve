"""Per-observation reporting: confirmed state, before the action."""

import asyncio
from dataclasses import FrozenInstanceError
from typing import Any, cast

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
    State,
)


class Form(State):
    name = "form"
    transitions = {"sent": "submit"}

    def detect(self, world):
        return {"form shown": world["stage"] == "form"}

    def act(self, world, ctx):
        ctx["events"].append("act:form")
        world["stage"] = "sent"
        return Expect("sent")


class Sent(State):
    name = "sent"
    final = True

    def detect(self, world):
        return world["stage"] == "sent"


def test_observation_fires_before_act_and_on_final() -> None:
    events: list[str] = []
    seen: list[Observation] = []

    def on_observe(observation: Observation) -> None:
        seen.append(observation)
        events.append(f"observe:{observation.observed}")

    machine = Machine("demo", states=[Form(), Sent()])
    result = machine.run(
        {"stage": "form"}, {"events": events}, poll=0, on_observe=on_observe
    )

    assert isinstance(result, Finished)
    assert events == ["observe:form", "act:form", "observe:sent"]
    first, second = seen
    assert first.machine == "demo"
    assert first.cycle == 1
    assert first.observed == "form"
    assert first.candidates == ("form",)
    assert first.evidence == {
        "form": {"form shown": True},
        "sent": {"sent": False},
    }
    assert first.expected is None
    assert second.cycle == 2
    assert second.observed == "sent"
    assert second.expected == ("sent",)
    with pytest.raises(FrozenInstanceError):
        cast("Any", first).observed = "sent"


def test_unknown_turns_report_no_observation() -> None:
    seen: list[Observation] = []
    world: dict = {"stage": "nowhere", "waits": 0}

    def sleep(_seconds: float) -> None:
        world["waits"] += 1
        if world["waits"] == 2:
            world["stage"] = "sent"

    machine = Machine("demo", states=[Form(), Sent()])
    result = machine.run(world, {}, poll=0, sleep=sleep, on_observe=seen.append)

    assert isinstance(result, Finished)
    assert [o.observed for o in seen] == ["sent"]
    assert seen[0].cycle == 3


def test_ambiguous_turn_reports_no_observation() -> None:
    class Twin(State):
        name = "twin"
        final = True

        def detect(self, world):
            return True

    class Other(State):
        name = "other"
        final = True

        def detect(self, world):
            return True

    seen: list[Observation] = []
    machine = Machine("demo", states=[Twin(), Other()])
    with pytest.raises(Anomaly) as raised:
        machine.run({}, {}, poll=0, on_observe=seen.append)

    assert raised.value.kind == "ambiguous"
    assert seen == []


def test_raising_callback_ends_run_before_act() -> None:
    events: list[str] = []
    cycles: list[Cycle] = []

    def on_observe(_observation: Observation) -> None:
        raise RuntimeError("watcher down")

    machine = Machine("demo", states=[Form(), Sent()])
    with pytest.raises(RuntimeError, match="watcher down"):
        machine.run(
            {"stage": "form"},
            {"events": events},
            poll=0,
            on_observe=on_observe,
            on_cycle=cycles.append,
        )

    assert events == []
    assert len(cycles) == 1
    assert cycles[0].observed == "form"
    assert cycles[0].outcome is None


def test_evidence_is_a_copy() -> None:
    def on_observe(observation: Observation) -> None:
        observation.evidence["form"]["form shown"] = False

    machine = Machine("demo", states=[Form(), Sent()])
    machine.run({"stage": "form"}, {"events": []}, poll=0, on_observe=on_observe)

    assert machine.evidence["sent"] == {"sent": True}


def test_resume_reports_observations_with_fresh_numbering() -> None:
    class Gate(State):
        name = "gate"
        handoff = True
        need = "a code"
        transitions = {"sent": "code accepted"}

        def detect(self, world):
            return world["stage"] == "gate"

        def act(self, world, ctx):
            if ctx.get("code"):
                world["stage"] = "sent"
                return Expect("sent")
            return Done()

    seen: list[Observation] = []
    world = {"stage": "gate"}
    ctx: dict = {}
    machine = Machine("demo", states=[Gate(), Sent()])
    paused = machine.run(world, ctx, poll=0, on_observe=seen.append)
    assert paused.state == "gate"
    ctx["code"] = "123456"
    result = machine.resume(world, ctx, poll=0, on_observe=seen.append)

    assert isinstance(result, Finished)
    assert [(o.cycle, o.observed) for o in seen] == [
        (1, "gate"),
        (1, "gate"),
        (2, "sent"),
    ]


def test_async_observation_fires_before_act() -> None:
    events: list[str] = []

    class AsyncForm(AsyncState):
        name = "form"
        transitions = {"sent": "submit"}

        async def detect(self, world):
            return world["stage"] == "form"

        async def act(self, world, ctx):
            events.append("act:form")
            world["stage"] = "sent"
            return Expect("sent")

    class AsyncSent(AsyncState):
        name = "sent"
        final = True

        async def detect(self, world):
            return world["stage"] == "sent"

    async def on_observe(observation: Observation) -> None:
        events.append(f"observe:{observation.observed}")

    machine = AsyncMachine("demo", states=[AsyncForm(), AsyncSent()])
    result = asyncio.run(
        machine.run({"stage": "form"}, {}, poll=0, on_observe=on_observe)
    )

    assert isinstance(result, Finished)
    assert events == ["observe:form", "act:form", "observe:sent"]
