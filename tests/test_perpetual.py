"""Perpetual mode tests: cycling, resting, clean stop, guards off."""

import time
from types import SimpleNamespace

import pytest

from expect_observe import (
    Anomaly,
    Expect,
    Finished,
    Machine,
    MachineAlreadyRan,
    State,
    Stay,
)


class FakePage:
    def __init__(self, screen: str) -> None:
        self.screen = screen


class CycleA(State):
    name = "a"
    transitions = {"b": ""}
    timeout = None

    def detect(self, page):
        return page.screen == "a"

    def act(self, page, ctx):
        ctx["acts"] += 1
        page.screen = "b"
        return Expect("b")


class CycleB(State):
    name = "b"
    transitions = {"a": ""}
    timeout = None

    def detect(self, page):
        return page.screen == "b"

    def act(self, page, ctx):
        ctx["acts"] += 1
        page.screen = "a"
        return Expect("a")


class Idle(State):
    name = "idle"
    timeout = None

    def detect(self, page):
        return page.screen == "idle"

    def act(self, page, ctx):
        ctx["acts"] += 1
        return Stay()


class DictStopIdle(State):
    name = "idle"
    timeout = None

    def detect(self, page):
        return True

    def act(self, page, ctx):
        ctx["acts"] += 1
        ctx["stop"] = ctx["acts"] >= 3
        return Stay()


class ObjectStopIdle(State):
    name = "idle"
    timeout = None

    def detect(self, page):
        return True

    def act(self, page, ctx):
        ctx.acts += 1
        ctx.should_stop = ctx.acts >= 4
        return Stay()


class Only(State):
    name = "only"
    final = True

    def detect(self, page):
        return True


class Working(State):
    name = "working"
    transitions = {"finished": ""}
    timeout = None

    def detect(self, page):
        return page.screen == "working"

    def act(self, page, ctx):
        page.screen = "finished"
        return Expect("finished")


class FinishedState(State):
    name = "finished"
    final = True

    def detect(self, page):
        return page.screen == "finished"


def cycling_machine(**kwargs) -> Machine:
    """Two states handing the page back and forth, no final state."""
    return Machine("cycle", states=[CycleA(), CycleB()], perpetual=True, **kwargs)


def resting_machine(**kwargs) -> Machine:
    """One resting state that stays, guards off as configured."""
    return Machine("rest", states=[Idle()], perpetual=True, **kwargs)


def test_perpetual_cycles_without_final_and_stops_cleanly() -> None:
    machine = cycling_machine()
    ctx = {"acts": 0}
    result = machine.run(
        FakePage("a"),
        ctx,
        poll=0,
        max_cycles=None,
        should_stop=lambda: ctx["acts"] >= 10,
    )
    assert result.state in ("a", "b")
    assert ctx["acts"] == 10
    assert machine.observed[("a", "b")]["count"] >= 4
    assert machine.observed[("b", "a")]["count"] >= 4


def test_perpetual_run_is_still_a_single_run() -> None:
    machine = resting_machine(max_acts_per_state=None)
    ctx = {"acts": 0}
    result = machine.run(
        FakePage("idle"),
        ctx,
        poll=0,
        max_cycles=None,
        should_stop=lambda: ctx["acts"] >= 3,
    )
    assert result == Finished("idle")
    with pytest.raises(MachineAlreadyRan):
        machine.run(FakePage("idle"), ctx, poll=0, max_cycles=None)


def test_resting_stay_without_act_budget() -> None:
    machine = resting_machine(max_acts_per_state=None)
    ctx = {"acts": 0}
    result = machine.run(
        FakePage("idle"),
        ctx,
        poll=0,
        max_cycles=None,
        should_stop=lambda: ctx["acts"] >= 200,
    )
    assert result == Finished("idle")
    assert ctx["acts"] == 200


def test_resting_stay_still_bounded_when_budget_kept() -> None:
    machine = resting_machine(max_acts_per_state=5)
    with pytest.raises(Anomaly) as excinfo:
        machine.run(FakePage("idle"), {"acts": 0}, poll=0, max_cycles=None)
    assert excinfo.value.kind == "act_budget"


def test_timeout_none_disables_the_clock() -> None:
    machine = resting_machine(max_acts_per_state=None)
    ctx = {"acts": 0}
    started = time.time()
    result = machine.run(
        FakePage("idle"),
        ctx,
        poll=0.02,
        max_cycles=None,
        should_stop=lambda: ctx["acts"] >= 10,
    )
    assert result == Finished("idle")
    assert time.time() - started >= 0.15


def test_max_cycles_none_runs_past_the_default_cap() -> None:
    machine = cycling_machine()
    ctx = {"acts": 0}
    machine.run(
        FakePage("a"),
        ctx,
        poll=0,
        max_cycles=None,
        should_stop=lambda: ctx["acts"] >= 1500,
    )
    assert ctx["acts"] == 1500


def test_max_cycles_cap_still_raises_when_set() -> None:
    machine = cycling_machine()
    with pytest.raises(Anomaly) as excinfo:
        machine.run(FakePage("a"), {"acts": 0}, poll=0, max_cycles=7)
    assert excinfo.value.kind == "max_cycles"


def test_anomaly_still_raises_in_perpetual_mode() -> None:
    machine = resting_machine(max_acts_per_state=None)
    seen: list[str] = []
    with pytest.raises(Anomaly) as excinfo:
        machine.on_anomaly(lambda anomaly: seen.append(anomaly.kind))
        machine.run(
            FakePage("nowhere"),
            {"acts": 0},
            poll=0,
            max_cycles=None,
        )
    assert excinfo.value.kind == "unknown"
    assert seen == ["unknown"]


def test_stop_signal_in_dict_context() -> None:
    machine = Machine(
        "dict-stop",
        states=[DictStopIdle()],
        perpetual=True,
        max_acts_per_state=None,
    )
    ctx = {"acts": 0, "stop": False}
    assert machine.run(FakePage("idle"), ctx, poll=0, max_cycles=None) == Finished(
        "idle"
    )
    assert ctx["acts"] == 3


def test_stop_signal_on_object_context() -> None:
    machine = Machine(
        "obj",
        states=[ObjectStopIdle()],
        perpetual=True,
        max_acts_per_state=None,
    )
    ctx = SimpleNamespace(acts=0, should_stop=False)
    assert machine.run(FakePage("idle"), ctx, poll=0, max_cycles=None) == Finished(
        "idle"
    )
    assert ctx.acts == 4


def test_defaults_unchanged() -> None:
    machine = Machine("plain", states=[Only()])
    assert machine.perpetual is False
    assert machine.max_acts_per_state == 20
    assert machine.states["only"].timeout == 120.0
    assert machine.run(FakePage("x"), ctx=None, poll=0) == Finished("only")


def test_final_state_still_ends_a_perpetual_run() -> None:
    machine = Machine("escape", states=[Working(), FinishedState()], perpetual=True)
    result = machine.run(FakePage("working"), ctx=None, poll=0, max_cycles=None)
    assert result == Finished("finished")


def test_invalid_max_cycles_raises() -> None:
    with pytest.raises(ValueError, match="max_cycles"):
        resting_machine().run(FakePage("idle"), {"acts": 0}, poll=0, max_cycles=0)
