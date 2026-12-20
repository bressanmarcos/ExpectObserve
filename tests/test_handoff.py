"""Handoff pauses: resume continues the execution, terminal endings refuse."""

import time
from pathlib import Path
from typing import Any

import pytest

from expect_observe import (
    Anomaly,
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
    """Handoff state: pauses until the caller supplies the code."""

    name = "awaiting"
    transitions = {"end": "code accepted", "awaiting": "still waiting"}
    handoff = True
    need = "one-time code"

    def __init__(self):
        self.acts = 0

    def detect(self, world):
        return world["screen"] == "awaiting"

    def act(self, world, ctx):
        self.acts += 1
        if not ctx.get("code"):
            return Done()
        world["screen"] = "end"
        return Expect("end")


class End(State):
    name = "end"
    final = True

    def detect(self, world):
        return world["screen"] == "end"


def build(**kwargs):
    return Machine("handoff", states=[Start(), Awaiting(), End()], **kwargs)


def test_resume_continues_same_job_and_instances():
    machine = build()
    world = {"screen": "start"}
    ctx = {"code": None}
    assert machine.run(world, ctx, poll=0) == Paused("awaiting", "one-time code")
    awaiting = machine.states["awaiting"]
    assert awaiting.acts == 1
    ctx["code"] = "000000"
    assert machine.resume(world, ctx, poll=0) == Finished("end")
    # Same instance served both stretches: self survived the pause.
    assert machine.states["awaiting"] is awaiting
    assert awaiting.acts == 2


def test_second_run_refused_while_paused_and_after_resume():
    machine = build()
    world = {"screen": "start"}
    ctx = {"code": None}
    assert machine.run(world, ctx, poll=0) == Paused("awaiting", "one-time code")
    with pytest.raises(MachineAlreadyRan, match="resume"):
        machine.run(world, ctx, poll=0)
    ctx["code"] = "000000"
    assert machine.resume(world, ctx, poll=0) == Finished("end")
    with pytest.raises(MachineAlreadyRan):
        machine.run(world, ctx, poll=0)


def test_resume_rediscoveres_state_changed_during_pause(tmp_path: Path):
    store = tmp_path / "observed.json"
    machine = build(store=store)
    world = {"screen": "start"}
    assert machine.run(world, {"code": None}, poll=0) == Paused(
        "awaiting", "one-time code"
    )
    # The human acted and the world moved on its own.
    world["screen"] = "end"
    assert machine.resume(world, {"code": None}, poll=0) == Finished("end")
    assert machine.observed[("awaiting", "end")]["count"] == 1
    assert build(store=store).observed[("awaiting", "end")]["count"] == 1


def test_double_handoff_each_pause_resumes():
    machine = build()
    world = {"screen": "start"}
    ctx = {"code": None}
    assert machine.run(world, ctx, poll=0) == Paused("awaiting", "one-time code")
    # Resume too early: the state pauses again instead of ending.
    assert machine.resume(world, ctx, poll=0) == Paused("awaiting", "one-time code")
    ctx["code"] = "000000"
    assert machine.resume(world, ctx, poll=0) == Finished("end")


class BudgetHandoff(State):
    name = "awaiting"
    transitions = {"end": ""}
    handoff = True
    need = "one-time code"

    def __init__(self):
        self.acts = 0

    def detect(self, world):
        return world["screen"] == "awaiting"

    def act(self, world, ctx):
        self.acts += 1
        if self.acts % 2 == 1:
            return Stay()
        if not ctx.get("code"):
            return Done()
        world["screen"] = "end"
        return Expect("end")


def test_resume_resets_act_budget():
    machine = Machine(
        "budget",
        states=[Start(), BudgetHandoff(), End()],
        max_acts_per_state=2,
    )
    world = {"screen": "start"}
    ctx = {"code": None}
    # Two acts in the handoff state spend the whole budget, then pause.
    assert machine.run(world, ctx, poll=0) == Paused("awaiting", "one-time code")
    ctx["code"] = "000000"
    # A fresh budget lets the same state act twice more after resume.
    assert machine.resume(world, ctx, poll=0) == Finished("end")


class SlowHandoff(State):
    name = "awaiting"
    transitions = {"end": ""}
    handoff = True
    need = "one-time code"
    timeout = 0.05

    def detect(self, world):
        return world["screen"] == "awaiting"

    def act(self, world, ctx):
        if not ctx.get("code"):
            time.sleep(0.08)
            return Done()
        world["screen"] = "end"
        return Expect("end")


def test_resume_resets_timeout_clock():
    machine = Machine("slow", states=[Start(), SlowHandoff(), End()])
    world = {"screen": "start"}
    ctx = {"code": None}
    # The pause lands after the state timeout would have expired.
    assert machine.run(world, ctx, poll=0) == Paused("awaiting", "one-time code")
    ctx["code"] = "000000"
    assert machine.resume(world, ctx, poll=0) == Finished("end")


def test_resume_refused_without_run():
    with pytest.raises(ResumeNotAllowed, match="not run yet"):
        build().resume({"screen": "start"}, {}, poll=0)
    assert issubclass(ResumeNotAllowed, RuntimeError)


def test_resume_refused_after_final():
    machine = build()
    assert machine.run({"screen": "end"}, {}, poll=0) == Finished("end")
    with pytest.raises(ResumeNotAllowed, match="final state"):
        machine.resume({"screen": "end"}, {}, poll=0)


class Quitter(State):
    name = "start"

    def detect(self, world):
        return True

    def act(self, world, ctx):
        return Done()


def test_resume_refused_after_done_outside_handoff():
    machine = Machine("quit", states=[Quitter(), End()])
    assert machine.run({"screen": "start"}, {}, poll=0) == Finished("start")
    with pytest.raises(ResumeNotAllowed, match="not a handoff"):
        machine.resume({"screen": "start"}, {}, poll=0)


def test_resume_refused_after_anomaly():
    machine = build()
    with pytest.raises(Anomaly):
        machine.run({"screen": "nowhere"}, {}, poll=0)
    with pytest.raises(ResumeNotAllowed, match="anomaly"):
        machine.resume({"screen": "start"}, {}, poll=0)


class Idle(State):
    name = "idle"
    timeout = None

    def detect(self, world):
        return world["screen"] == "idle"

    def act(self, world, ctx):
        ctx["acts"] += 1
        return Stay()


def test_resume_refused_after_perpetual_stop():
    machine = Machine("rest", states=[Idle()], perpetual=True, max_acts_per_state=None)
    ctx = {"acts": 0}
    result = machine.run(
        {"screen": "idle"},
        ctx,
        poll=0,
        max_cycles=None,
        should_stop=lambda: ctx["acts"] >= 3,
    )
    assert result == Finished("idle")
    with pytest.raises(ResumeNotAllowed, match="stopped"):
        machine.resume({"screen": "idle"}, ctx, poll=0, max_cycles=None)


class Vigil(State):
    name = "vigil"
    transitions = {"awaiting": ""}
    timeout = None

    def detect(self, world):
        return world["screen"] == "vigil"

    def act(self, world, ctx):
        ctx["acts"] += 1
        if ctx["acts"] >= 2 and not ctx.get("handed_off"):
            ctx["handed_off"] = True
            world["screen"] = "awaiting"
            return Expect("awaiting")
        return Stay()


def test_perpetual_handoff_pause_resume_then_stop():
    machine = Machine(
        "vigilance",
        states=[Vigil(), Awaiting(), End()],
        perpetual=True,
        max_acts_per_state=None,
    )
    world = {"screen": "vigil"}
    ctx: dict[str, Any] = {"acts": 0, "code": None}
    assert machine.run(world, ctx, poll=0, max_cycles=None) == Paused(
        "awaiting", "one-time code"
    )
    # The human clears the condition and the world returns to vigil.
    world["screen"] = "vigil"
    result = machine.resume(
        world,
        ctx,
        poll=0,
        max_cycles=None,
        should_stop=lambda: ctx["acts"] >= 5,
    )
    assert result == Finished("vigil")
    with pytest.raises(ResumeNotAllowed, match="stopped"):
        machine.resume(world, ctx, poll=0, max_cycles=None)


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
    result = machine.run(world, ctx, poll=0)
    assert result == Finished("end")
    assert seen == [Paused("awaiting", "one-time code")]
    # Resolved inline: nothing is left paused to resume.
    with pytest.raises(ResumeNotAllowed):
        machine.resume(world, ctx, poll=0)


def test_on_handoff_returning_false_leaves_job_paused():
    machine = build()
    world = {"screen": "start"}
    ctx = {"code": None}
    machine.on_handoff(lambda paused: False)
    result = machine.run(world, ctx, poll=0)
    assert result == Paused("awaiting", "one-time code")
    ctx["code"] = "000000"
    assert machine.resume(world, ctx, poll=0) == Finished("end")


def test_on_handoff_resolves_second_pause_during_resume():
    machine = build()
    world = {"screen": "start"}
    ctx = {"code": None}
    assert machine.run(world, ctx, poll=0) == Paused("awaiting", "one-time code")

    # Resume without the code yet: the callback supplies it inline.
    def collect_code(paused):
        ctx["code"] = "000000"
        return True

    machine.on_handoff(collect_code)
    assert machine.resume(world, ctx, poll=0) == Finished("end")


class NeedlessHandoff(State):
    name = "awaiting"
    transitions = {"end": ""}
    handoff = True

    def detect(self, world):
        return world["screen"] == "awaiting"


def test_handoff_state_must_declare_need():
    with pytest.raises(ValueError, match="need"):
        Machine("needless", states=[Start(), NeedlessHandoff(), End()])
