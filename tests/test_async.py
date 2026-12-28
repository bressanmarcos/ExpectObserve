"""Async machine and shared-core scenarios run through both loops."""

import asyncio
from typing import Any, cast

import pytest

from expect_observe import (
    Anomaly,
    AsyncMachine,
    AsyncState,
    Expect,
    Finished,
    Machine,
    MachineAlreadyRan,
    Paused,
    State,
    Stay,
)


class Start(State):
    name = "start"
    transitions = {"awaiting": "", "entering": ""}

    def detect(self, world):
        return world["screen"] == "start"

    def act(self, world, ctx):
        world["screen"] = "awaiting"
        return Expect("awaiting", "entering")


class Awaiting(State):
    name = "awaiting"
    transitions = {"entering": "code supplied"}
    handoff = True

    def detect(self, world, ctx):
        return world["screen"] == "awaiting" and not ctx.get("code")


class Entering(State):
    name = "entering"
    transitions = {"end": "code accepted"}

    def detect(self, world, ctx):
        return world["screen"] == "awaiting" and bool(ctx.get("code"))

    def act(self, world, ctx):
        world["screen"] = "end"
        return Expect("end")


class End(State):
    name = "end"
    final = True

    def detect(self, world):
        return world["screen"] == "end"


class AsyncStart(AsyncState):
    name = "start"
    transitions = {"awaiting": "", "entering": ""}

    async def detect(self, world):
        return world["screen"] == "start"

    async def act(self, world, ctx):
        world["screen"] = "awaiting"
        return Expect("awaiting", "entering")


class AsyncAwaiting(AsyncState):
    name = "awaiting"
    transitions = {"entering": "code supplied"}
    handoff = True

    async def detect(self, world, ctx):
        return world["screen"] == "awaiting" and not ctx.get("code")


class AsyncEntering(AsyncState):
    name = "entering"
    transitions = {"end": "code accepted"}

    async def detect(self, world, ctx):
        return world["screen"] == "awaiting" and bool(ctx.get("code"))

    async def act(self, world, ctx):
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
        return Machine(
            "demo", states=[Start(), Awaiting(), Entering(), End()], poll=0, **kwargs
        )
    return AsyncMachine(
        "demo",
        states=[AsyncStart(), AsyncAwaiting(), AsyncEntering(), AsyncEnd()],
        poll=0,
        **kwargs,
    )


def drive(kind, machine, method, world, ctx):
    """Call a machine method through the loop matching ``kind``."""
    call = getattr(machine, method)
    if kind == "sync":
        return call(world, ctx)
    return asyncio.run(call(world, ctx))


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_handoff_pause_and_continue(kind):
    machine = build(kind)
    world = {"screen": "start"}
    ctx = {"code": None}
    assert drive(kind, machine, "run", world, ctx) == Paused("awaiting")
    ctx["code"] = "000000"
    assert drive(kind, machine, "run", world, ctx) == Finished("end")
    with pytest.raises(MachineAlreadyRan):
        drive(kind, machine, "run", world, ctx)


def test_derived_async_identities_run_through_handoff_and_callbacks():
    class HomePage(AsyncState):
        transitions = {"Verify2FA": "verify"}

        async def detect(self, world):
            return world["stage"] == "home"

        async def act(self, world, ctx):
            world["stage"] = "verify"
            return Expect("Verify2FA")

    class Verify2FA(AsyncState):
        handoff = True

        async def detect(self, world):
            return world["stage"] == "verify"

    class HTTPResponse(AsyncState):
        final = True

        async def detect(self, world):
            return world["stage"] == "done"

    async def main():
        machine = AsyncMachine(
            "demo", states=[HomePage(), Verify2FA(), HTTPResponse()], poll=0
        )
        observed = []

        async def collect(observation):
            observed.append(observation.observed)

        machine.on_observe(collect)
        world = {"stage": "home"}
        assert await machine.run(world, {}) == Paused("Verify2FA")
        world["stage"] = "done"
        assert await machine.run(world, {}) == Finished("HTTPResponse")
        assert observed == ["HomePage", "Verify2FA", "HTTPResponse"]
        assert [s.label for s in machine.snapshot().states] == [
            "HomePage",
            "Verify2FA",
            "HTTPResponse",
        ]
        assert 'state "Verify2FA" as Verify2FA' in machine.to_mermaid()

    asyncio.run(main())


def test_async_instance_name_override_updates_omitted_label():
    class HomePage(AsyncState):
        final = True

        async def detect(self, world):
            return True

    async def main():
        state = HomePage()
        state.name = "custom state"
        machine = AsyncMachine("demo", states=[state], poll=0)
        assert state.label == "custom state"
        assert machine.snapshot().states[0].label == "custom state"
        assert await machine.run({}, {}) == Finished("custom state")

    asyncio.run(main())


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
    assert seen == [Paused("awaiting")]


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_anomaly_and_run_refused(kind):
    machine = build(kind)
    with pytest.raises(Anomaly) as excinfo:
        drive(kind, machine, "run", {"screen": "nowhere"}, {})
    assert excinfo.value.kind == "unknown"
    with pytest.raises(MachineAlreadyRan, match="anomaly"):
        drive(kind, machine, "run", {"screen": "start"}, {})


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_perpetual_stop(kind):
    ctx = {"acts": 0}
    settings: dict[str, Any] = {
        "perpetual": True,
        "max_acts_per_state": None,
        "poll": 0,
        "max_cycles": None,
        "should_stop": lambda: ctx["acts"] >= 3,
    }
    if kind == "sync":
        machine = Machine("rest", states=[Idle()], **settings)
    else:
        machine = AsyncMachine("rest", states=[AsyncIdle()], **settings)
    result = drive(kind, machine, "run", {"screen": "idle"}, ctx)
    assert result == Finished("idle")
    assert ctx["acts"] == 3


def test_mixing_sync_and_async_states_is_refused():
    with pytest.raises(ValueError, match="do not mix"):
        Machine("mixed", states=cast("Any", [Start(), AsyncEnd()]), poll=0)
    with pytest.raises(ValueError, match="do not mix"):
        AsyncMachine("mixed", states=cast("Any", [AsyncStart(), End()]), poll=0)


def test_async_evidence_collection_is_sequential():
    order = []
    active = 0
    peak = 0

    class Probe(AsyncState):
        async def detect(self, world):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            order.append(self.name)
            await asyncio.sleep(0)
            active -= 1
            return world["screen"] == self.name

    def make_state(state_name, is_final=False):
        if is_final:

            class FinalProbe(Probe):
                name = state_name
                final = True

            return FinalProbe()

        class ActingProbe(Probe):
            name = state_name
            transitions = {"end": ""}

            async def act(self, world, ctx):
                world["screen"] = "end"
                return Expect("end")

        return ActingProbe()

    machine = AsyncMachine(
        "probe", states=[make_state("start"), make_state("end", is_final=True)], poll=0
    )
    result = asyncio.run(machine.run({"screen": "start"}, {}))
    assert result == Finished("end")
    assert peak == 1
    assert order[:2] == ["start", "end"]


def test_async_sleep_is_injectable():
    pauses = []

    async def fake_sleep(seconds):
        pauses.append(seconds)

    machine = AsyncMachine(
        "demo",
        states=[AsyncStart(), AsyncAwaiting(), AsyncEntering(), AsyncEnd()],
        poll=0.25,
        sleep=fake_sleep,
    )
    ctx = {"code": "000000"}
    result = asyncio.run(machine.run({"screen": "start"}, ctx))
    assert result == Finished("end")
    assert pauses == [0.25, 0.25]


def test_async_diagrams_and_observe_share_the_core():
    machine = AsyncMachine(
        "demo",
        states=[AsyncStart(), AsyncAwaiting(), AsyncEntering(), AsyncEnd()],
        poll=0,
    )
    assert "start --> awaiting" in machine.to_mermaid()
    assert asyncio.run(machine.observe({"screen": "awaiting"}, ctx={})) == "awaiting"
    assert asyncio.run(machine.matched({"screen": "end"})) == ["end"]
