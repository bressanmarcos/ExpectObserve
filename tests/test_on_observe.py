"""Per-observation reporting: every turn, before the action."""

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
    NearMiss,
    Observation,
    ObserverError,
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
    machine.on_observe(on_observe, wait=True)
    result = machine.run({"stage": "form"}, {"events": events}, poll=0)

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
    assert first.kind == "confirmed"
    assert first.near_misses == ()
    assert second.cycle == 2
    assert second.observed == "sent"
    assert second.expected == ("sent",)
    with pytest.raises(FrozenInstanceError):
        cast("Any", first).candidates = ("sent",)


def test_unknown_turns_report_unknown_observations() -> None:
    seen: list[Observation] = []
    world: dict = {"stage": "nowhere", "waits": 0}

    def sleep(_seconds: float) -> None:
        world["waits"] += 1
        if world["waits"] == 2:
            world["stage"] = "sent"

    machine = Machine("demo", states=[Form(), Sent()])
    machine.on_observe(seen.append, wait=True)
    result = machine.run(world, {}, poll=0, sleep=sleep)

    assert isinstance(result, Finished)
    assert [o.kind for o in seen] == ["unknown", "unknown", "confirmed"]
    assert [o.observed for o in seen] == [None, None, "sent"]
    assert [o.candidates for o in seen] == [(), (), ("sent",)]
    assert [o.cycle for o in seen] == [1, 2, 3]
    # Evidence travels on unknown turns too.
    assert seen[0].evidence["form"] == {"form shown": False}
    assert seen[0].near_misses == ()


def test_unknown_observation_carries_near_misses() -> None:
    class Almost(State):
        name = "almost"
        final = True

        def detect(self, world):
            return {"shown": True, "ready": False}

    seen: list[Observation] = []
    machine = Machine("demo", states=[Almost()], unknown_grace_cycles=0)
    machine.on_observe(seen.append, wait=True)
    with pytest.raises(Anomaly) as raised:
        machine.run({}, {}, poll=0)

    assert raised.value.kind == "unknown"
    assert len(seen) == 1
    assert seen[0].kind == "unknown"
    assert seen[0].observed is None
    assert seen[0].candidates == ()
    assert seen[0].near_misses == (NearMiss(state="almost", missing=("ready",)),)
    assert seen[0].near_misses == raised.value.near_misses


def test_ambiguous_turn_reports_tied_candidates() -> None:
    class Twin(State):
        name = "twin"
        final = True

        def detect(self, world):
            return {"twin shown": True, "ready": True}

    class Other(State):
        name = "other"
        final = True

        def detect(self, world):
            return True

    class Almost(State):
        name = "almost"
        final = True

        def detect(self, world):
            return {"shown": True, "ready": False}

    seen: list[Observation] = []
    machine = Machine("demo", states=[Twin(), Other(), Almost()])
    machine.on_observe(seen.append, wait=True)
    with pytest.raises(Anomaly) as raised:
        machine.run({}, {}, poll=0)

    assert raised.value.kind == "ambiguous"
    assert len(seen) == 1
    assert seen[0].kind == "ambiguous"
    assert seen[0].observed is None
    assert seen[0].candidates == ("twin", "other")
    assert seen[0].near_misses == (NearMiss(state="almost", missing=("ready",)),)


def test_tie_broken_by_priority_reports_one_candidate() -> None:
    class Page(State):
        name = "page"
        final = True

        def detect(self, world):
            return True

    class Banner(State):
        name = "banner"
        priority = 1
        final = True

        def detect(self, world):
            return True

    seen: list[Observation] = []
    machine = Machine("demo", states=[Page(), Banner()])
    machine.on_observe(seen.append, wait=True)
    result = machine.run({}, {}, poll=0)

    assert isinstance(result, Finished)
    assert len(seen) == 1
    assert seen[0].kind == "confirmed"
    assert seen[0].observed == "banner"
    assert seen[0].candidates == ("banner",)
    # The losing match is out of the candidates, not the evidence.
    assert seen[0].evidence["page"] == {"page": True}


def test_raising_callback_ends_run_before_act() -> None:
    events: list[str] = []
    cycles: list[Cycle] = []

    def on_observe(_observation: Observation) -> None:
        raise RuntimeError("watcher down")

    machine = Machine("demo", states=[Form(), Sent()])
    machine.on_observe(on_observe, wait=True, suppress=False)
    machine.on_cycle(cycles.append, wait=True)
    with pytest.raises(ObserverError) as raised:
        machine.run(
            {"stage": "form"},
            {"events": events},
            poll=0,
        )

    assert isinstance(raised.value.__cause__, ExceptionGroup)
    assert isinstance(raised.value.__cause__.exceptions[0], RuntimeError)
    assert events == []
    assert len(cycles) == 1
    assert cycles[0].observed == "form"
    assert cycles[0].outcome is None


def test_evidence_is_a_copy() -> None:
    def on_observe(observation: Observation) -> None:
        observation.evidence["form"]["form shown"] = False

    machine = Machine("demo", states=[Form(), Sent()])
    machine.on_observe(on_observe, wait=True)
    machine.run({"stage": "form"}, {"events": []}, poll=0)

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
    machine.on_observe(seen.append, wait=True)
    paused = machine.run(world, ctx, poll=0)
    assert paused.state == "gate"
    ctx["code"] = "123456"
    result = machine.resume(world, ctx, poll=0)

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
    machine.on_observe(on_observe, wait=True)
    result = asyncio.run(machine.run({"stage": "form"}, {}, poll=0))

    assert isinstance(result, Finished)
    assert events == ["observe:form", "act:form", "observe:sent"]


def test_async_unknown_turn_reports_observation() -> None:
    seen: list[Observation] = []
    world: dict = {"stage": "nowhere", "waits": 0}

    class AsyncSent(AsyncState):
        name = "sent"
        final = True

        async def detect(self, world):
            return world["stage"] == "sent"

    async def on_observe(observation: Observation) -> None:
        seen.append(observation)

    async def sleep(_seconds: float) -> None:
        world["waits"] += 1
        world["stage"] = "sent"

    machine = AsyncMachine("demo", states=[AsyncSent()])
    machine.on_observe(on_observe, wait=True)
    result = asyncio.run(machine.run(world, {}, poll=0, sleep=sleep))

    assert isinstance(result, Finished)
    assert [o.kind for o in seen] == ["unknown", "confirmed"]
    assert [o.observed for o in seen] == [None, "sent"]
