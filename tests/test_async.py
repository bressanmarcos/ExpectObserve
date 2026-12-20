"""Async machine and shared-core scenarios run through both loops."""

import asyncio
from typing import Any, cast

import pytest

from expect_observe import (
    Anomaly,
    AsyncMachine,
    AsyncState,
    Done,
    Expect,
    Finished,
    Machine,
    MachineAlreadyRan,
    Paused,
    ResumeNotAllowed,
    State,
    Stay,
)


class Start(State):
    name = "start"
    transitions = {"awaiting": ""}

    def detect(self, world):
        return world["screen"] == "start"

    def act(self, world, ctx):
        world["screen"] = "awaiting"
        return Expect("awaiting")


class Awaiting(State):
    name = "awaiting"
    transitions = {"end": "code accepted"}
    handoff = True
    need = "one-time code"

    def detect(self, world):
        return world["screen"] == "awaiting"

    def act(self, world, ctx):
        if not ctx.get("code"):
            return Done()
        world["screen"] = "end"
        return Expect("end")


class End(State):
    name = "end"
    final = True

    def detect(self, world):
        return world["screen"] == "end"


class AsyncStart(AsyncState):
    name = "start"
    transitions = {"awaiting": ""}

    async def detect(self, world):
        return world["screen"] == "start"

    async def act(self, world, ctx):
        world["screen"] = "awaiting"
        return Expect("awaiting")


class AsyncAwaiting(AsyncState):
    name = "awaiting"
    transitions = {"end": "code accepted"}
    handoff = True
    need = "one-time code"

    async def detect(self, world):
        return world["screen"] == "awaiting"

    async def act(self, world, ctx):
        if not ctx.get("code"):
            return Done()
        world["screen"] = "end"
        return Expect("end")


class AsyncEnd(AsyncState):
    name = "end"
    final = True

    async def detect(self, world):
        return world["screen"] == "end"


class Idle(State):
    name = "idle"
    timeout = None

    def detect(self, world):
        return world["screen"] == "idle"

    def act(self, world, ctx):
        ctx["acts"] += 1
        return Stay()


class AsyncIdle(AsyncState):
    name = "idle"
    timeout = None

    async def detect(self, world):
        return world["screen"] == "idle"

    async def act(self, world, ctx):
        ctx["acts"] += 1
        return Stay()


def build(kind, **kwargs):
    if kind == "sync":
        return Machine("demo", states=[Start(), Awaiting(), End()], **kwargs)
    return AsyncMachine(
        "demo", states=[AsyncStart(), AsyncAwaiting(), AsyncEnd()], **kwargs
    )


def drive(kind, machine, method, world, ctx, **kwargs):
    """Call run or resume through the loop matching ``kind``."""
    call = getattr(machine, method)
    if kind == "sync":
        return call(world, ctx, poll=0, **kwargs)
    return asyncio.run(call(world, ctx, poll=0, **kwargs))


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_handoff_pause_and_resume(kind):
    machine = build(kind)
    world = {"screen": "start"}
    ctx = {"code": None}
    assert drive(kind, machine, "run", world, ctx) == Paused(
        "awaiting", "one-time code"
    )
    with pytest.raises(MachineAlreadyRan):
        drive(kind, machine, "run", world, ctx)
    ctx["code"] = "000000"
    assert drive(kind, machine, "resume", world, ctx) == Finished("end")
    with pytest.raises(ResumeNotAllowed):
        drive(kind, machine, "resume", world, ctx)


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_on_handoff_resolves_inline(kind):
    machine = build(kind)
    world = {"screen": "start"}
    ctx = {"code": None}
    seen = []
    if kind == "sync":

        def collect(paused):
            seen.append(paused)
            ctx["code"] = "000000"
            return True

    else:

        async def collect(paused):
            seen.append(paused)
            ctx["code"] = "000000"
            return True

    machine.on_handoff(collect)
    result = drive(kind, machine, "run", world, ctx)
    assert result == Finished("end")
    assert seen == [Paused("awaiting", "one-time code")]


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_anomaly_and_resume_refused(kind):
    machine = build(kind)
    with pytest.raises(Anomaly) as excinfo:
        drive(kind, machine, "run", {"screen": "nowhere"}, {})
    assert excinfo.value.kind == "unknown"
    with pytest.raises(ResumeNotAllowed):
        drive(kind, machine, "resume", {"screen": "start"}, {})


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_perpetual_stop(kind):
    if kind == "sync":
        machine = Machine(
            "rest", states=[Idle()], perpetual=True, max_acts_per_state=None
        )
    else:
        machine = AsyncMachine(
            "rest", states=[AsyncIdle()], perpetual=True, max_acts_per_state=None
        )
    ctx = {"acts": 0}
    result = drive(
        kind,
        machine,
        "run",
        {"screen": "idle"},
        ctx,
        max_cycles=None,
        should_stop=lambda: ctx["acts"] >= 3,
    )
    assert result == Finished("idle")
    assert ctx["acts"] == 3


def test_mixing_sync_and_async_states_is_refused():
    with pytest.raises(ValueError, match="do not mix"):
        Machine("mixed", states=cast("Any", [Start(), AsyncEnd()]))
    with pytest.raises(ValueError, match="do not mix"):
        AsyncMachine("mixed", states=cast("Any", [AsyncStart(), End()]))


def test_async_evidence_collection_is_sequential():
    order = []
    active = 0
    peak = 0

    def make_state(state_name, is_final=False):
        class Probe(AsyncState):
            name = state_name
            final = is_final
            transitions = {} if is_final else {"end": ""}

            async def detect(self, world):
                nonlocal active, peak
                active += 1
                peak = max(peak, active)
                order.append(self.name)
                await asyncio.sleep(0)
                active -= 1
                return world["screen"] == self.name

            async def act(self, world, ctx):
                world["screen"] = "end"
                return Expect("end")

        return Probe()

    machine = AsyncMachine(
        "probe", states=[make_state("start"), make_state("end", is_final=True)]
    )
    result = asyncio.run(machine.run({"screen": "start"}, {}, poll=0))
    assert result == Finished("end")
    assert peak == 1
    assert order[:2] == ["start", "end"]


def test_async_sleep_is_injectable():
    pauses = []

    async def fake_sleep(seconds):
        pauses.append(seconds)

    machine = AsyncMachine("demo", states=[AsyncStart(), AsyncAwaiting(), AsyncEnd()])
    ctx = {"code": "000000"}
    result = asyncio.run(
        machine.run({"screen": "start"}, ctx, poll=0.25, sleep=fake_sleep)
    )
    assert result == Finished("end")
    assert pauses == [0.25, 0.25]


def test_async_diagrams_and_observe_share_the_core():
    machine = AsyncMachine("demo", states=[AsyncStart(), AsyncAwaiting(), AsyncEnd()])
    assert "start --> awaiting" in machine.to_mermaid()
    assert asyncio.run(machine.observe({"screen": "awaiting"})) == "awaiting"
    assert asyncio.run(machine.matched({"screen": "end"})) == ["end"]
