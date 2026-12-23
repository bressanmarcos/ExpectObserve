"""Reobservation right before act: abort, flags, budget, async."""

import asyncio
from typing import Any, cast

import pytest

from expect_observe import AsyncMachine, AsyncState, Expect, Machine, State


class Vanishing(State):
    """Matches on observation, gone by the reobservation."""

    name = "vanishing"
    transitions = {"end": ""}

    def __init__(self) -> None:
        self.detects = 0
        self.acts = 0

    def detect(self, world):
        self.detects += 1
        if self.detects == 2:
            world["screen"] = "end"
            return False
        return world["screen"] == "vanishing"

    def act(self, world, ctx):
        self.acts += 1
        world["screen"] = "end"
        return Expect("end")


class End(State):
    name = "end"
    final = True

    def detect(self, world):
        return world["screen"] == "end"


class AsyncVanishing(AsyncState):
    name = "vanishing"
    transitions = {"end": ""}

    def __init__(self) -> None:
        self.detects = 0
        self.acts = 0

    async def detect(self, world):
        self.detects += 1
        if self.detects == 2:
            world["screen"] = "end"
            return False
        return world["screen"] == "vanishing"

    async def act(self, world, ctx):
        self.acts += 1
        world["screen"] = "end"
        return Expect("end")


class AsyncEnd(AsyncState):
    name = "end"
    final = True

    async def detect(self, world):
        return world["screen"] == "end"


def test_reobserve_is_on_by_default_and_aborts_stale_act() -> None:
    state = Vanishing()
    sleeps: list[float] = []
    machine = Machine("demo", states=[state, End()], poll=5, sleep=sleeps.append)
    result = machine.run({"screen": "vanishing"}, ctx={})
    assert machine.reobserve_before_act is True
    assert state.reobserve_before_act is None
    assert result.state == "end"
    assert state.acts == 0
    assert sleeps == []


def test_aborted_act_consumes_no_budget() -> None:
    class Flicker(State):
        name = "flicker"
        transitions = {"end": ""}

        def __init__(self) -> None:
            self.detects = 0

        def detect(self, world, ctx=None):
            self.detects += 1
            if self.detects == 2:
                return False
            return not (ctx and ctx.get("done"))

        def act(self, world, ctx):
            ctx["done"] = True
            return Expect("end")

    class DoneEnd(State):
        name = "end"
        final = True

        def detect(self, world, ctx=None):
            return bool(ctx and ctx.get("done"))

    machine = Machine(
        "demo", states=[Flicker(), DoneEnd()], max_acts_per_state=1, poll=0
    )
    result = machine.run({}, ctx={})
    assert result.state == "end"


def test_machine_flag_turns_reobservation_off() -> None:
    state = Vanishing()
    machine = Machine("demo", states=[state, End()], reobserve_before_act=False, poll=0)
    result = machine.run({"screen": "vanishing"}, ctx={})
    assert result.state == "end"
    assert state.acts == 1


def test_state_flag_turns_reobservation_off() -> None:
    class NoReobserve(Vanishing):
        reobserve_before_act = False

    state = NoReobserve()
    machine = Machine("demo", states=[state, End()], poll=0)
    result = machine.run({"screen": "vanishing"}, ctx={})
    assert result.state == "end"
    assert state.acts == 1


def test_state_flag_turns_reobservation_back_on() -> None:
    class Reobserve(Vanishing):
        reobserve_before_act = True

    state = Reobserve()
    machine = Machine("demo", states=[state, End()], reobserve_before_act=False, poll=0)
    result = machine.run({"screen": "vanishing"}, ctx={})
    assert result.state == "end"
    assert state.acts == 0


def test_async_reobservation_aborts_stale_act() -> None:
    state = AsyncVanishing()
    machine = AsyncMachine("demo", states=[state, AsyncEnd()], poll=0)
    result = asyncio.run(machine.run({"screen": "vanishing"}, ctx={}))
    assert result.state == "end"
    assert state.acts == 0


def test_reobserve_flags_are_validated() -> None:
    with pytest.raises(ValueError, match="reobserve_before_act"):
        Machine(
            "demo",
            states=[Vanishing(), End()],
            reobserve_before_act=cast("Any", "yes"),
            poll=0,
        )

    class BadFlag(Vanishing):
        reobserve_before_act = cast("Any", "sometimes")

    with pytest.raises(ValueError, match="reobserve_before_act"):
        Machine("demo", states=[BadFlag(), End()], poll=0)
