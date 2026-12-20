"""one_step() runs an execution step by step, stopping right before each action."""

import asyncio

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
    MachineAlreadyRan,
    Observation,
    Paused,
    State,
)


class Step(State):
    goes_to = ""

    def detect(self, world):
        return world["stage"] == self.name

    def act(self, world, ctx):
        world["acts"].append(self.name)
        world["stage"] = self.goes_to
        return Expect(self.goes_to)


class A(Step):
    name = "a"
    goes_to = "b"
    transitions = {"b": ""}


class B(Step):
    name = "b"
    goes_to = "c"
    transitions = {"c": ""}


class C(State):
    name = "c"
    final = True

    def detect(self, world):
        return world["stage"] == "c"


class Gate(State):
    name = "gate"
    handoff = True
    need = "approval"
    transitions = {"c": ""}

    def detect(self, world):
        return world["stage"] == "gate"

    def act(self, world, ctx):
        world["acts"].append("gate")
        if not ctx.get("approved"):
            return Done()
        world["stage"] = "c"
        return Expect("c")


def chain() -> Machine:
    return Machine("chain", states=[A(), B(), C()])


def world_at(stage: str) -> dict:
    return {"stage": stage, "acts": []}


def test_the_first_step_only_observes() -> None:
    seen: list[tuple[str, ...]] = []
    machine = chain()
    machine.on_observe(lambda observation: seen.append(observation.candidates))
    world = world_at("a")

    assert machine.one_step(world, {}, poll=0) is None
    assert world["acts"] == []
    assert seen == [("a",)]


def test_each_step_runs_one_action_and_stops_before_the_next() -> None:
    machine = chain()
    world = world_at("a")

    assert machine.one_step(world, {}, poll=0) is None
    assert machine.one_step(world, {}, poll=0) is None
    assert world["acts"] == ["a"]
    assert machine.one_step(world, {}, poll=0) == Finished("c")
    assert world["acts"] == ["a", "b"]


def test_a_cycle_is_reported_once_when_its_turn_finishes() -> None:
    cycles: list[tuple[int, str | None]] = []
    machine = chain()
    machine.on_cycle(lambda cycle: cycles.append((cycle.cycle, cycle.outcome)))
    world = world_at("a")

    machine.one_step(world, {}, poll=0)
    assert cycles == []
    machine.one_step(world, {}, poll=0)
    assert cycles == [(1, "expect:b")]
    machine.one_step(world, {}, poll=0)
    assert [number for number, _ in cycles] == [1, 2, 3]


def test_unknown_cycles_are_observed_through_by_default() -> None:
    world = world_at("between")
    observed: list[int] = []
    machine = chain()
    machine.on_observe(lambda observation: observed.append(observation.cycle))

    def settle(_seconds: float) -> None:
        world["stage"] = "a"

    assert machine.one_step(world, {}, poll=0, sleep=settle) is None
    assert observed == [1, 2]
    assert world["acts"] == []


def test_every_observation_also_stops_at_an_unknown_one() -> None:
    world = world_at("between")
    rests: list[float] = []
    machine = chain()

    def rest(seconds: float) -> None:
        rests.append(seconds)

    assert machine.one_step(world, {}, sleep=rest, every_observation=True) is None
    assert rests == []
    world["stage"] = "a"
    assert machine.one_step(world, {}, sleep=rest, every_observation=True) is None
    assert rests == [3.0]
    assert world["acts"] == []


def test_every_observation_stops_before_an_anomaly_raises() -> None:
    anomalies: list[str] = []
    machine = Machine("chain", states=[A(), B(), C()], unknown_grace_cycles=0)
    machine.on_anomaly(lambda anomaly: anomalies.append(anomaly.kind))
    world = world_at("nowhere")

    assert machine.one_step(world, {}, poll=0, every_observation=True) is None
    assert anomalies == []
    with pytest.raises(Anomaly, match="unknown"):
        machine.one_step(world, {}, poll=0, every_observation=True)
    assert anomalies == ["unknown"]


def test_without_the_flag_an_anomaly_raises_in_the_step_that_observed_it() -> None:
    machine = Machine("chain", states=[A(), B(), C()], unknown_grace_cycles=0)
    with pytest.raises(Anomaly, match="unknown"):
        machine.one_step(world_at("nowhere"), {}, poll=0)


def test_run_continues_a_stepped_execution() -> None:
    machine = chain()
    world = world_at("a")
    machine.one_step(world, {}, poll=0)

    assert machine.run(world, {}, poll=0) == Finished("c")
    assert world["acts"] == ["a", "b"]


def test_a_rejected_argument_keeps_the_step() -> None:
    machine = chain()
    world = world_at("a")
    machine.one_step(world, {}, poll=0)

    with pytest.raises(ValueError):
        machine.one_step(world, {}, poll=-1)
    assert machine.one_step(world, {}, poll=0) is None
    assert world["acts"] == ["a"]


def test_a_handoff_pause_continues_through_one_step() -> None:
    machine = Machine("gate", states=[Gate(), C()])
    world = world_at("gate")
    ctx: dict = {}

    assert machine.one_step(world, ctx, poll=0) is None
    assert machine.one_step(world, ctx, poll=0) == Paused("gate", "approval")
    ctx["approved"] = True
    assert machine.one_step(world, ctx, poll=0) is None
    assert world["acts"] == ["gate"]
    assert machine.one_step(world, ctx, poll=0) == Finished("c")
    assert world["acts"] == ["gate", "gate"]


def test_a_finished_execution_takes_no_more_steps() -> None:
    machine = chain()
    world = world_at("c")
    assert machine.one_step(world, {}, poll=0) == Finished("c")
    with pytest.raises(MachineAlreadyRan):
        machine.one_step(world, {}, poll=0)


def test_a_world_changed_between_steps_is_never_acted_on() -> None:
    cycles: list[Cycle] = []
    machine = chain()
    machine.on_cycle(cycles.append)
    world = world_at("a")
    machine.one_step(world, {}, poll=0)

    world["stage"] = "b"
    assert machine.one_step(world, {}, poll=0) is None
    assert world["acts"] == []
    assert cycles[0].outcome == "aborted"


def test_max_cycles_counts_across_steps() -> None:
    machine = chain()
    world = world_at("a")
    machine.one_step(world, {}, poll=0, max_cycles=2)
    machine.one_step(world, {}, poll=0, max_cycles=2)
    with pytest.raises(Anomaly, match="max_cycles"):
        machine.one_step(world, {}, poll=0, max_cycles=2)


def test_should_stop_ends_the_execution_before_the_next_action() -> None:
    machine = chain()
    world = world_at("a")
    machine.one_step(world, {}, poll=0)
    stopped = machine.one_step(world, {}, poll=0, should_stop=lambda: True)
    assert stopped == Finished("b")
    assert world["acts"] == ["a"]


class AsyncA(AsyncState):
    name = "a"
    transitions = {"c": ""}

    async def detect(self, world):
        return world["stage"] == "a"

    async def act(self, world, ctx):
        world["acts"].append("a")
        world["stage"] = "c"
        return Expect("c")


class AsyncC(AsyncState):
    name = "c"
    final = True

    async def detect(self, world):
        return world["stage"] == "c"


def test_the_async_machine_steps_too() -> None:
    async def main() -> None:
        observed: list[Observation] = []
        machine = AsyncMachine("chain", states=[AsyncA(), AsyncC()])

        async def note(observation: Observation) -> None:
            observed.append(observation)

        machine.on_observe(note)
        world = world_at("a")
        assert await machine.one_step(world, {}, poll=0) is None
        assert world["acts"] == []
        assert await machine.one_step(world, {}, poll=0) == Finished("c")
        assert world["acts"] == ["a"]
        assert len(observed) == 2

    asyncio.run(main())
