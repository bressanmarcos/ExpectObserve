"""step() runs an execution step by step, stopping right before each action."""

import asyncio

import pytest

from expect_observe import (
    Anomaly,
    AsyncMachine,
    AsyncState,
    Cycle,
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
    transitions = {"approved": ""}

    def detect(self, world, ctx):
        return world["stage"] == "gate" and not ctx.get("approved")


class Approved(State):
    name = "approved"
    transitions = {"c": ""}

    def detect(self, world, ctx):
        return world["stage"] == "gate" and bool(ctx.get("approved"))

    def act(self, world, ctx):
        world["acts"].append("approved")
        world["stage"] = "c"
        return Expect("c")


def chain(**kwargs) -> Machine:
    kwargs.setdefault("poll", 0)
    return Machine("chain", states=[A(), B(), C()], **kwargs)


def world_at(stage: str) -> dict:
    return {"stage": stage, "acts": []}


def test_the_first_step_only_observes() -> None:
    seen: list[tuple[str, ...]] = []
    machine = chain()
    machine.on_observe(lambda observation: seen.append(observation.candidates))
    world = world_at("a")

    assert machine.step(world, {}) is None
    assert world["acts"] == []
    assert seen == [("a",)]


def test_each_step_runs_one_action_and_stops_before_the_next() -> None:
    machine = chain()
    world = world_at("a")

    assert machine.step(world, {}) is None
    assert machine.step(world, {}) is None
    assert world["acts"] == ["a"]
    assert machine.step(world, {}) == Finished("c")
    assert world["acts"] == ["a", "b"]


def test_a_cycle_is_reported_once_when_its_turn_finishes() -> None:
    cycles: list[tuple[int, str | None]] = []
    machine = chain()
    machine.on_cycle(lambda cycle: cycles.append((cycle.cycle, cycle.outcome)))
    world = world_at("a")

    machine.step(world, {})
    assert cycles == []
    machine.step(world, {})
    assert cycles == [(1, "expect:b")]
    machine.step(world, {})
    assert [number for number, _ in cycles] == [1, 2, 3]


def test_unknown_cycles_are_observed_through_by_default() -> None:
    world = world_at("between")
    observed: list[int] = []

    def settle(_seconds: float) -> None:
        world["stage"] = "a"

    machine = chain(sleep=settle)
    machine.on_observe(lambda observation: observed.append(observation.cycle))

    assert machine.step(world, {}) is None
    assert observed == [1, 2]
    assert world["acts"] == []


def test_without_only_valid_states_it_also_stops_at_an_unknown_one() -> None:
    world = world_at("between")
    rests: list[float] = []
    machine = chain(poll=3.0, sleep=rests.append)

    assert machine.step(world, {}, only_valid_states=False) is None
    assert rests == []
    world["stage"] = "a"
    assert machine.step(world, {}, only_valid_states=False) is None
    assert rests == [3.0]
    assert world["acts"] == []


def test_without_only_valid_states_it_stops_before_an_anomaly_raises() -> None:
    anomalies: list[str] = []
    machine = chain(unknown_grace_cycles=0)
    machine.on_anomaly(lambda anomaly: anomalies.append(anomaly.kind))
    world = world_at("nowhere")

    assert machine.step(world, {}, only_valid_states=False) is None
    assert anomalies == []
    with pytest.raises(Anomaly, match="unknown"):
        machine.step(world, {}, only_valid_states=False)
    assert anomalies == ["unknown"]


def test_by_default_an_anomaly_raises_in_the_step_that_observed_it() -> None:
    machine = chain(unknown_grace_cycles=0)
    with pytest.raises(Anomaly, match="unknown"):
        machine.step(world_at("nowhere"), {})


def test_run_continues_a_stepped_execution() -> None:
    machine = chain()
    world = world_at("a")
    machine.step(world, {})

    assert machine.run(world, {}) == Finished("c")
    assert world["acts"] == ["a", "b"]


def test_a_handoff_pauses_in_the_step_that_observed_it() -> None:
    machine = Machine("gate", states=[Gate(), Approved(), C()], poll=0)
    world = world_at("gate")
    ctx: dict = {}

    assert machine.step(world, ctx) == Paused("gate")
    assert machine.step(world, ctx) == Paused("gate")
    ctx["approved"] = True
    assert machine.step(world, ctx) is None
    assert world["acts"] == []
    assert machine.step(world, ctx) == Finished("c")
    assert world["acts"] == ["approved"]


def test_a_finished_execution_takes_no_more_steps() -> None:
    machine = chain()
    world = world_at("c")
    assert machine.step(world, {}) == Finished("c")
    with pytest.raises(MachineAlreadyRan):
        machine.step(world, {})


def test_a_world_changed_between_steps_is_never_acted_on() -> None:
    cycles: list[Cycle] = []
    machine = chain()
    machine.on_cycle(cycles.append)
    world = world_at("a")
    machine.step(world, {})

    world["stage"] = "b"
    assert machine.step(world, {}) is None
    assert world["acts"] == []
    assert cycles[0].outcome == "aborted"


def test_max_cycles_counts_across_steps() -> None:
    machine = chain(max_cycles=2)
    world = world_at("a")
    machine.step(world, {})
    machine.step(world, {})
    with pytest.raises(Anomaly, match="max_cycles"):
        machine.step(world, {})


def test_max_cycles_counts_across_a_handoff_pause() -> None:
    machine = Machine("gate", states=[Gate(), Approved(), C()], poll=0, max_cycles=1)
    world = world_at("gate")
    assert machine.run(world, {}) == Paused("gate")
    with pytest.raises(Anomaly, match="max_cycles"):
        machine.run(world, {"approved": True})


def test_should_stop_ends_the_execution_before_the_next_action() -> None:
    stop = [False]
    machine = chain(should_stop=lambda: stop[0])
    world = world_at("a")
    machine.step(world, {})
    stop[0] = True
    assert machine.step(world, {}) == Finished("b")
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
        machine = AsyncMachine("chain", states=[AsyncA(), AsyncC()], poll=0)

        async def note(observation: Observation) -> None:
            observed.append(observation)

        machine.on_observe(note)
        world = world_at("a")
        assert await machine.step(world, {}) is None
        assert world["acts"] == []
        assert await machine.step(world, {}) == Finished("c")
        assert world["acts"] == ["a"]
        assert len(observed) == 2

    asyncio.run(main())
