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
    kwargs.setdefault("poll", 0)
    return Machine("instances", states=[state or Counting(), End()], **kwargs)


def test_supplied_instance_is_the_one_that_runs():
    state = Counting(tag="injected")
    machine = build(state)
    assert machine.states["start"] is state
    assert machine.run({"screen": "start"}, ctx={}) == Finished("end")
    assert state.tag == "injected"
    assert state.acts == 1
    assert state.detects >= 1


def test_fresh_machine_gets_fresh_instances():
    first = build()
    assert first.run({"screen": "start"}, ctx={}) == Finished("end")
    second = build()
    assert second.states["start"] is not first.states["start"]
    assert second.run({"screen": "start"}, ctx={}) == Finished("end")
    # Per-run counters start clean on the fresh instance.
    assert second.states["start"].acts == 1


def test_second_run_is_refused():
    machine = build()
    assert machine.run({"screen": "start"}, ctx={}) == Finished("end")
    with pytest.raises(MachineAlreadyRan, match="already run"):
        machine.run({"screen": "start"}, ctx={})
    assert issubclass(MachineAlreadyRan, RuntimeError)


def test_run_spent_even_when_it_ends_in_anomaly():
    machine = build()
    with pytest.raises(Anomaly) as excinfo:
        machine.run({"screen": "nowhere"}, ctx={})
    assert excinfo.value.kind == "unknown"
    with pytest.raises(MachineAlreadyRan):
        machine.run({"screen": "start"}, ctx={})


def test_store_preserves_learning_between_recreated_machines(tmp_path: Path):
    store = tmp_path / "observed.json"

    def build_jump():
        return Machine("jump", states=[Jump(), End()], store=store, poll=0)

    first = build_jump()
    assert first.run({"screen": "jump"}, ctx={}) == Finished("end")
    assert first.observed[("jump", "end")]["dynamic"]

    # A recreated machine loads what the earlier run learned.
    second = build_jump()
    assert second.observed[("jump", "end")]["count"] == 1
    assert second.observed[("jump", "end")]["dynamic"]
    assert "jump --> end : dynamic x1" in second.to_mermaid()

    assert second.run({"screen": "jump"}, ctx={}) == Finished("end")
    assert build_jump().observed[("jump", "end")]["count"] == 2


def test_world_needs_no_framework_surface():
    # A plain dict is a valid world: the framework calls nothing on it.
    machine = build(Counting())
    assert machine.run({"screen": "start"}, ctx={}) == Finished("end")


def test_instance_name_override_updates_only_an_omitted_label():
    class HomePage(State):
        final = True

        def detect(self, world):
            return True

    class ExplicitLabel(State):
        label = "ExplicitLabel"
        final = True

        def detect(self, world):
            return True

    state = HomePage()
    state.name = "custom state"
    machine = Machine("instance-label", states=[state], poll=0)
    assert state.label == "custom state"
    assert machine.snapshot().states[0].label == "custom state"

    explicit = ExplicitLabel()
    explicit.name = "custom explicit"
    machine = Machine("explicit-label", states=[explicit], poll=0)
    assert explicit.label == "ExplicitLabel"


def test_derived_names_work_with_strict_transitions_and_callbacks():
    class HomePage(State):
        transitions = {"HTTPResponse": "submit"}

        def detect(self, world):
            return world["stage"] == "home"

        def act(self, world, ctx):
            world["stage"] = "done"
            return Expect("HTTPResponse")

    class HTTPResponse(State):
        final = True

        def detect(self, world):
            return world["stage"] == "done"

    machine = Machine(
        "demo", states=[HomePage(), HTTPResponse()], mode="strict", poll=0
    )
    observations = []
    machine.on_observe(observations.append)
    assert machine.run({"stage": "home"}, {}) == Finished("HTTPResponse")
    assert [observation.observed for observation in observations] == [
        "HomePage",
        "HTTPResponse",
    ]
    assert observations[1].expected == ("HTTPResponse",)


def test_sleep_callback_receives_poll_seconds():
    pauses = []
    machine = build(Counting(), poll=0.25, sleep=pauses.append)
    machine.run({"screen": "start"}, ctx={})
    assert pauses == [0.25]


def test_negative_poll_is_rejected():
    with pytest.raises(ValueError, match="poll"):
        build(Counting(), poll=-1)
