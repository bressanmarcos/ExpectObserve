"""Handoff pauses: observed, continued by run(), terminal endings refuse."""

import time
from pathlib import Path
from typing import Any

import pytest

from expect_observe import (
    Anomaly,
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
    transitions = {"code_needed": "", "code_ready": ""}

    def detect(self, world):
        return world["screen"] == "start"

    def act(self, world, ctx):
        world["screen"] = "code"
        return Expect("code_needed", "code_ready")


class CodeNeeded(State):
    """Handoff state: observed while the caller has not supplied the code."""

    name = "code_needed"
    label = "Waiting for the one-time code"
    transitions = {"code_ready": "code supplied"}
    handoff = True

    def detect(self, world, ctx):
        return world["screen"] == "code" and not ctx.get("code")


class CodeReady(State):
    name = "code_ready"
    transitions = {"end": "code accepted"}

    def __init__(self):
        self.acts = 0

    def detect(self, world, ctx):
        return world["screen"] == "code" and bool(ctx.get("code"))

    def act(self, world, ctx):
        self.acts += 1
        world["screen"] = "end"
        return Expect("end")


class End(State):
    name = "end"
    final = True

    def detect(self, world):
        return world["screen"] == "end"


def build(**kwargs):
    kwargs.setdefault("poll", 0)
    return Machine(
        "handoff", states=[Start(), CodeNeeded(), CodeReady(), End()], **kwargs
    )


def test_observing_a_handoff_pauses_before_any_action():
    cycles = []
    machine = build()
    machine.on_cycle(cycles.append)
    assert machine.run({"screen": "start"}, {"code": None}) == Paused("code_needed")
    assert cycles[-1].observed == "code_needed"
    assert cycles[-1].outcome is None


def test_run_continues_the_same_execution_and_instances():
    machine = build()
    world = {"screen": "start"}
    ctx = {"code": None}
    assert machine.run(world, ctx) == Paused("code_needed")
    ready = machine.states["code_ready"]
    ctx["code"] = "000000"
    assert machine.run(world, ctx) == Finished("end")
    assert machine.states["code_ready"] is ready
    assert ready.acts == 1
    assert machine.observed[("code_needed", "code_ready")]["count"] == 1


def test_run_continues_a_pause_and_refuses_after_the_end():
    machine = build()
    world = {"screen": "start"}
    ctx = {"code": None}
    assert machine.run(world, ctx) == Paused("code_needed")
    ctx["code"] = "000000"
    assert machine.run(world, ctx) == Finished("end")
    with pytest.raises(MachineAlreadyRan):
        machine.run(world, ctx)


def test_continuing_rediscovers_a_state_changed_during_the_pause(tmp_path: Path):
    store = tmp_path / "observed.json"
    machine = build(store=store)
    world = {"screen": "start"}
    assert machine.run(world, {"code": None}) == Paused("code_needed")
    # The human acted and the world moved on its own.
    world["screen"] = "end"
    assert machine.run(world, {"code": None}) == Finished("end")
    assert machine.observed[("code_needed", "end")]["count"] == 1
    assert build(store=store).observed[("code_needed", "end")]["count"] == 1


def test_continued_too_early_the_execution_pauses_again():
    machine = build()
    world = {"screen": "start"}
    ctx = {"code": None}
    assert machine.run(world, ctx) == Paused("code_needed")
    assert machine.run(world, ctx) == Paused("code_needed")
    ctx["code"] = "000000"
    assert machine.run(world, ctx) == Finished("end")


def test_a_pause_costs_no_action_budget():
    machine = build(max_acts_per_state=1)
    world = {"screen": "start"}
    ctx = {"code": None}
    for _ in range(3):
        assert machine.run(world, ctx) == Paused("code_needed")
    ctx["code"] = "000000"
    assert machine.run(world, ctx) == Finished("end")


class SlowCodeNeeded(CodeNeeded):
    name = "code_needed"
    timeout = 0.05


def test_time_spent_paused_never_times_the_handoff_out():
    machine = Machine(
        "slow", states=[Start(), SlowCodeNeeded(), CodeReady(), End()], poll=0
    )
    world = {"screen": "start"}
    ctx = {"code": None}
    assert machine.run(world, ctx) == Paused("code_needed")
    time.sleep(0.08)
    assert machine.run(world, ctx) == Paused("code_needed")
    ctx["code"] = "000000"
    assert machine.run(world, ctx) == Finished("end")


def test_run_refused_after_final():
    machine = build()
    assert machine.run({"screen": "end"}, {}) == Finished("end")
    with pytest.raises(MachineAlreadyRan, match="final state"):
        machine.run({"screen": "end"}, {})


def test_run_refused_after_anomaly():
    machine = build()
    with pytest.raises(Anomaly):
        machine.run({"screen": "nowhere"}, {})
    with pytest.raises(MachineAlreadyRan, match="anomaly"):
        machine.run({"screen": "start"}, {})


class Idle(State):
    name = "idle"
    timeout = None

    def detect(self, world):
        return world["screen"] == "idle"

    def act(self, world, ctx):
        ctx["acts"] += 1
        return Stay()


def test_run_refused_after_perpetual_stop():
    ctx = {"acts": 0}
    machine = Machine(
        "rest",
        states=[Idle()],
        perpetual=True,
        max_acts_per_state=None,
        poll=0,
        max_cycles=None,
        should_stop=lambda: ctx["acts"] >= 3,
    )
    assert machine.run({"screen": "idle"}, ctx) == Finished("idle")
    with pytest.raises(MachineAlreadyRan, match="stopped"):
        machine.run({"screen": "idle"}, ctx)


class Vigil(State):
    name = "vigil"
    transitions = {"code_needed": ""}
    timeout = None

    def detect(self, world):
        return world["screen"] == "vigil"

    def act(self, world, ctx):
        ctx["acts"] += 1
        if ctx["acts"] >= 2 and not ctx.get("handed_off"):
            ctx["handed_off"] = True
            world["screen"] = "code"
            return Expect("code_needed")
        return Stay()


def test_perpetual_handoff_pause_continue_then_stop():
    ctx: dict[str, Any] = {"acts": 0, "code": None}
    machine = Machine(
        "vigilance",
        states=[Vigil(), CodeNeeded(), CodeReady(), End()],
        perpetual=True,
        max_acts_per_state=None,
        poll=0,
        max_cycles=None,
        should_stop=lambda: ctx["acts"] >= 5,
    )
    world = {"screen": "vigil"}
    assert machine.run(world, ctx) == Paused("code_needed")
    # The human clears the condition and the world returns to vigil.
    world["screen"] = "vigil"
    assert machine.run(world, ctx) == Finished("vigil")
    with pytest.raises(MachineAlreadyRan, match="stopped"):
        machine.run(world, ctx)


def test_on_handoff_callback_resolves_pause_inside_run():
    machine = build()
    world = {"screen": "start"}
    ctx = {"code": None}
    seen = []

    def collect_code(paused):
        seen.append(paused)
        ctx["code"] = "000000"
        return True

    machine.on_handoff(collect_code)
    assert machine.run(world, ctx) == Finished("end")
    assert seen == [Paused("code_needed")]
    with pytest.raises(MachineAlreadyRan):
        machine.run(world, ctx)


def test_on_handoff_returning_false_leaves_the_execution_paused():
    machine = build()
    world = {"screen": "start"}
    ctx = {"code": None}
    machine.on_handoff(lambda paused: False)
    assert machine.run(world, ctx) == Paused("code_needed")
    ctx["code"] = "000000"
    assert machine.run(world, ctx) == Finished("end")


def test_on_handoff_resolves_second_pause_after_continuing():
    machine = build()
    world = {"screen": "start"}
    ctx = {"code": None}
    assert machine.run(world, ctx) == Paused("code_needed")

    def collect_code(paused):
        ctx["code"] = "000000"
        return True

    machine.on_handoff(collect_code)
    assert machine.run(world, ctx) == Finished("end")


class ActingFinal(End):
    name = "end"

    def act(self, world, ctx):
        return None


class ActingHandoff(CodeNeeded):
    name = "code_needed"

    def act(self, world, ctx):
        return None


class FinalHandoff(CodeNeeded):
    final = True


def test_a_final_state_defining_act_is_rejected():
    with pytest.raises(ValueError, match="'end': a final state has no act"):
        Machine("x", states=[Start(), CodeNeeded(), CodeReady(), ActingFinal()])


def test_a_handoff_state_defining_act_is_rejected():
    with pytest.raises(ValueError, match="'code_needed': a handoff state has no act"):
        Machine("x", states=[Start(), ActingHandoff(), CodeReady(), End()])


def test_a_state_cannot_be_final_and_handoff():
    with pytest.raises(ValueError, match="final or handoff, not both"):
        Machine("x", states=[Start(), FinalHandoff(), CodeReady(), End()])
