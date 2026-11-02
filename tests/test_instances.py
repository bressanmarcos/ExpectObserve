"""State instances: supplied once, reused in the run, fresh per machine."""

from pathlib import Path

import pytest

from expect_observe import Anomaly, Expect, Finished, Machine, MachineAlreadyRan, State


class Counting(State):
    """State whose self must survive between detect and act."""

    name = "start"
    transitions = {"end": ""}

    def __init__(self, tag="counting"):
        self.tag = tag
        self.detects = 0
        self.acts = 0

    def detect(self, world):
        self.detects += 1
        return world["screen"] == "start"

    def act(self, world, ctx):
        self.acts += 1
        world["screen"] = "end"
        return Expect("end")


class Jump(State):
    """State reaching the end through an undeclared transition."""

    name = "jump"

    def detect(self, world):
        return world["screen"] == "jump"

    def act(self, world, ctx):
        world["screen"] = "end"
        return Expect("end")


class End(State):
    name = "end"
    final = True

    def detect(self, world):
        return world["screen"] == "end"


def build(state=None, **kwargs):
    return Machine("instances", states=[state or Counting(), End()], **kwargs)


def test_supplied_instance_is_the_one_that_runs():
    state = Counting(tag="injected")
    machine = build(state)
    assert machine.states["start"] is state
    assert machine.run({"screen": "start"}, ctx={}, poll=0) == Finished("end")
    assert state.tag == "injected"
    assert state.acts == 1
    assert state.detects >= 1


def test_fresh_machine_gets_fresh_instances():
    first = build()
    assert first.run({"screen": "start"}, ctx={}, poll=0) == Finished("end")
    second = build()
    assert second.states["start"] is not first.states["start"]
    assert second.run({"screen": "start"}, ctx={}, poll=0) == Finished("end")
    # Per-run counters start clean on the fresh instance.
    assert second.states["start"].acts == 1


def test_second_run_is_refused():
    machine = build()
    assert machine.run({"screen": "start"}, ctx={}, poll=0) == Finished("end")
    with pytest.raises(MachineAlreadyRan, match="already run"):
        machine.run({"screen": "start"}, ctx={}, poll=0)
    assert issubclass(MachineAlreadyRan, RuntimeError)


def test_run_spent_even_when_it_ends_in_anomaly():
    machine = build()
    with pytest.raises(Anomaly) as excinfo:
        machine.run({"screen": "nowhere"}, ctx={}, poll=0)
    assert excinfo.value.kind == "unknown"
    with pytest.raises(MachineAlreadyRan):
        machine.run({"screen": "start"}, ctx={}, poll=0)


def test_store_preserves_learning_between_recreated_machines(tmp_path: Path):
    store = tmp_path / "observed.json"

    def build_jump():
        return Machine("jump", states=[Jump(), End()], store=store)

    first = build_jump()
    assert first.run({"screen": "jump"}, ctx={}, poll=0) == Finished("end")
    assert first.observed[("jump", "end")]["dynamic"]

    # A recreated machine loads what the earlier run learned.
    second = build_jump()
    assert second.observed[("jump", "end")]["count"] == 1
    assert second.observed[("jump", "end")]["dynamic"]
    assert "jump --> end : dynamic x1" in second.to_mermaid()

    assert second.run({"screen": "jump"}, ctx={}, poll=0) == Finished("end")
    assert build_jump().observed[("jump", "end")]["count"] == 2


def test_world_needs_no_framework_surface():
    # A plain dict is a valid world: the framework calls nothing on it.
    machine = build(Counting())
    assert machine.run({"screen": "start"}, ctx={}, poll=0) == Finished("end")


def test_sleep_callback_receives_poll_seconds():
    pauses = []
    machine = build(Counting())
    machine.run({"screen": "start"}, ctx={}, poll=0.25, sleep=pauses.append)
    assert pauses == [0.25]


def test_negative_poll_is_rejected():
    machine = build(Counting())
    with pytest.raises(ValueError, match="poll"):
        machine.run({"screen": "start"}, ctx={}, poll=-1)
