"""Per-cycle reporting: every turn, exactly once, only on request."""

import asyncio
import json
import time
from dataclasses import FrozenInstanceError, asdict
from typing import Any, cast

import pytest

from expect_observe import (
    Anomaly,
    AsyncMachine,
    AsyncState,
    CallbackFailed,
    Cycle,
    Expect,
    Finished,
    Machine,
    MachineAlreadyRan,
    Paused,
    State,
    Stay,
)


class Form(State):
    name = "form"
    transitions = {"sent": "submit"}

    def detect(self, world):
        return {"form shown": world["stage"] == "form"}

    def act(self, world, ctx):
        world["stage"] = "sent"
        return Expect("sent")


class Sent(State):
    name = "sent"
    final = True

    def detect(self, world):
        return world["stage"] == "sent"


def test_normal_cycles_report_the_whole_turn() -> None:
    cycles: list[Cycle] = []
    machine = Machine("demo", states=[Form(), Sent()], poll=0)
    machine.on_cycle(cycles.append)
    result = machine.run({"stage": "form"}, {})

    assert isinstance(result, Finished)
    assert [c.cycle for c in cycles] == [1, 2]
    first, second = cycles
    assert first.machine == "demo"
    assert first.observed == "form"
    assert first.matched == ("form",)
    assert first.evidence == {
        "form": {"form shown": True},
        "sent": {"sent": False},
    }
    assert first.expected is None
    assert first.outcome == "expect:sent"
    assert set(first.detect_ms) == {"form", "sent"}
    assert all(ms >= 0 for ms in first.detect_ms.values())
    assert first.detector_errors == {}
    assert first.act_ms is not None and first.act_ms >= 0

    assert second.observed == "sent"
    assert second.expected == ("sent",)
    assert second.outcome is None
    assert second.act_ms is None

    with pytest.raises(FrozenInstanceError):
        cast("Any", first).observed = "sent"
    # A journal line needs no formatting from the caller.
    assert json.loads(json.dumps(asdict(first)))["outcome"] == "expect:sent"
    # Later cycles never mutate an earlier record.
    machine.evidence["form"]["form shown"] = False
    assert first.evidence["form"]["form shown"] is True


def test_outcome_spellings_distinguish_none_from_no_action() -> None:
    class Tidy(State):
        name = "tidy"
        transitions = {"wait": ""}

        def detect(self, world):
            return world["stage"] == "tidy"

        def act(self, world, ctx):
            world["stage"] = "wait"
            return None

    class Wait(State):
        name = "wait"
        transitions = {"end": ""}

        def detect(self, world):
            return world["stage"] == "wait"

        def act(self, world, ctx):
            if not ctx.get("waited"):
                ctx["waited"] = True
                return Stay()
            world["stage"] = "end"
            return Expect("end", "wait")

    class End(State):
        name = "end"
        final = True

        def detect(self, world):
            return world["stage"] == "end"

    cycles: list[Cycle] = []
    machine = Machine("demo", states=[Tidy(), Wait(), End()], poll=0)
    machine.on_cycle(cycles.append)
    machine.run({"stage": "tidy"}, {})
    assert [c.outcome for c in cycles] == [
        "none",
        "stay",
        "expect:end,wait",
        None,
    ]
    assert cycles[2].expected == ("wait",)


def test_unknown_cycles_and_unknown_anomaly_report() -> None:
    cycles: list[Cycle] = []
    events: list[str] = []

    def on_cycle(cycle: Cycle) -> None:
        cycles.append(cycle)
        events.append("cycle")

    def on_unknown(unknown: Any) -> None:
        events.append("unknown")

    world = ["form"]
    sleeps = iter(["loading", "loading", "loading"])

    def sleep(_seconds: float) -> None:
        world[0] = next(sleeps, "loading")

    class StageForm(Form):
        name = "form"

        def detect(self, world):
            return {"form shown": world[0] == "form"}

        def act(self, world, ctx):
            return Expect("sent")

    class StageSent(Sent):
        name = "sent"

        def detect(self, world):
            return world[0] == "sent"

    machine = Machine(
        "demo",
        states=[StageForm(), StageSent()],
        unknown_grace_cycles=1,
        poll=0,
        sleep=sleep,
    )
    with pytest.raises(Anomaly) as excinfo:
        machine.on_unknown(on_unknown)
        machine.on_cycle(on_cycle)
        machine.run(
            world,
            {},
        )

    assert excinfo.value.kind == "unknown"
    assert [c.observed for c in cycles] == ["form", None, None]
    assert cycles[1].matched == ()
    assert cycles[1].evidence["form"] == {"form shown": False}
    assert cycles[1].expected == ("sent",)
    assert cycles[1].outcome is None
    assert cycles[1].act_ms is None
    # The cycle reports before the episode callback.
    assert events == ["cycle", "cycle", "unknown", "cycle"]


def test_ambiguous_anomaly_reports_matched_before_on_anomaly() -> None:
    class Left(State):
        name = "left"
        final = True

        def detect(self, world):
            return True

    class Right(State):
        name = "right"
        final = True

        def detect(self, world):
            return True

    events: list[str] = []
    cycles: list[Cycle] = []

    def on_cycle(cycle: Cycle) -> None:
        cycles.append(cycle)
        events.append("cycle")

    machine = Machine("demo", states=[Left(), Right()], poll=0)
    with pytest.raises(Anomaly) as excinfo:
        machine.on_anomaly(lambda anomaly: events.append("anomaly"))
        machine.on_cycle(on_cycle)
        machine.run(
            {},
            {},
        )
    assert excinfo.value.kind == "ambiguous"
    assert len(cycles) == 1
    assert cycles[0].observed is None
    assert cycles[0].matched == ("left", "right")
    assert cycles[0].outcome is None
    assert events == ["cycle", "anomaly"]


def test_guard_anomaly_reports_the_cycle_that_never_acted() -> None:
    class Rest(State):
        name = "rest"
        transitions = {"end": ""}

        def detect(self, world):
            return world["stage"] == "rest"

        def act(self, world, ctx):
            return Stay()

    class End(State):
        name = "end"
        final = True

        def detect(self, world):
            return world["stage"] == "end"

    cycles: list[Cycle] = []
    machine = Machine("demo", states=[Rest(), End()], max_acts_per_state=1, poll=0)
    with pytest.raises(Anomaly) as excinfo:
        machine.on_cycle(cycles.append)
        machine.run({"stage": "rest"}, {})
    assert excinfo.value.kind == "act_budget"
    assert [c.outcome for c in cycles] == ["stay", None]
    assert cycles[1].observed == "rest"
    assert cycles[1].act_ms is None


def test_strict_undeclared_expectation_reports_its_outcome() -> None:
    class Leap(State):
        name = "leap"
        transitions = {"end": ""}

        def detect(self, world):
            return world["stage"] == "leap"

        def act(self, world, ctx):
            return Expect("elsewhere")

    class Elsewhere(State):
        name = "elsewhere"
        final = True

        def detect(self, world):
            return world["stage"] == "elsewhere"

    class End(State):
        name = "end"
        final = True

        def detect(self, world):
            return world["stage"] == "end"

    cycles: list[Cycle] = []
    machine = Machine(
        "demo", states=[Leap(), Elsewhere(), End()], mode="strict", poll=0
    )
    with pytest.raises(Anomaly) as excinfo:
        machine.on_cycle(cycles.append)
        machine.run({"stage": "leap"}, {})
    assert excinfo.value.kind == "undeclared"
    assert len(cycles) == 1
    assert cycles[0].outcome == "expect:elsewhere"
    assert cycles[0].act_ms is not None


def test_raising_detector_leaves_its_type_name_not_its_message() -> None:
    class Broken(State):
        name = "broken"
        transitions = {"sent": ""}

        def detect(self, world):
            raise ValueError("sensitive detail")

        def act(self, world, ctx):
            return Expect("sent")

    cycles: list[Cycle] = []
    machine = Machine("demo", states=[Broken(), Sent()], poll=0)
    machine.on_cycle(cycles.append)
    result = machine.run({"stage": "sent"}, {})
    assert isinstance(result, Finished)
    assert cycles[0].detector_errors == {"broken": "ValueError"}
    assert "broken" not in cycles[0].evidence
    assert "sensitive detail" not in repr(cycles[0])


def test_reobservation_abort_reports_aborted() -> None:
    class Vanishing(State):
        name = "vanishing"
        transitions = {"end": ""}

        def __init__(self) -> None:
            self.detects = 0
            self.acts = 0

        def detect(self, world):
            self.detects += 1
            if self.detects == 2:
                world["stage"] = "end"
                return False
            return world["stage"] == "vanishing"

        def act(self, world, ctx):
            self.acts += 1
            return Expect("end")

    class End(State):
        name = "end"
        final = True

        def detect(self, world):
            return world["stage"] == "end"

    state = Vanishing()
    cycles: list[Cycle] = []
    machine = Machine("demo", states=[state, End()], poll=0)
    machine.on_cycle(cycles.append)
    result = machine.run({"stage": "vanishing"}, {})
    assert isinstance(result, Finished)
    assert state.acts == 0
    assert [c.outcome for c in cycles] == ["aborted", None]
    assert cycles[0].observed == "vanishing"
    assert cycles[0].matched == ("vanishing",)
    assert cycles[0].act_ms is None
    assert set(cycles[0].detect_ms) == {"vanishing", "end"}


def test_raising_action_and_invalid_outcome_report() -> None:
    class Boom(State):
        name = "boom"
        transitions = {"end": ""}

        def detect(self, world):
            return True

        def act(self, world, ctx):
            raise RuntimeError("action failed")

    class End(State):
        name = "end"
        final = True

        def detect(self, world):
            return False

    cycles: list[Cycle] = []
    machine = Machine("demo", states=[Boom(), End()], poll=0)
    with pytest.raises(RuntimeError, match="action failed"):
        machine.on_cycle(cycles.append)
        machine.run({}, {})
    assert len(cycles) == 1
    assert cycles[0].outcome is None
    assert cycles[0].act_ms is not None

    class Wrong(Boom):
        def act(self, world, ctx):
            return "end"  # type: ignore[return-value]

    cycles = []
    machine = Machine("demo", states=[Wrong(), End()], poll=0)
    with pytest.raises(TypeError):
        machine.on_cycle(cycles.append)
        machine.run({}, {})
    assert cycles[0].outcome == "invalid:str"


def test_handoff_reports_before_callback_and_resume_renumbers() -> None:
    class Gate(State):
        name = "gate"
        handoff = True
        transitions = {"approved": ""}

        def detect(self, world, ctx):
            return world["stage"] == "gate" and not ctx.get("approved")

    class Approved(State):
        name = "approved"
        transitions = {"sent": ""}

        def detect(self, world, ctx):
            return world["stage"] == "gate" and bool(ctx.get("approved"))

        def act(self, world, ctx):
            world["stage"] = "sent"
            return Expect("sent")

    events: list[str] = []
    cycles: list[Cycle] = []

    def on_cycle(cycle: Cycle) -> None:
        cycles.append(cycle)
        events.append("cycle")

    world = {"stage": "gate"}
    ctx: dict[str, Any] = {}
    machine = Machine("demo", states=[Gate(), Approved(), Sent()], poll=0)
    machine.on_cycle(on_cycle)
    paused = machine.run(world, ctx)
    assert isinstance(paused, Paused)
    assert [(c.observed, c.outcome) for c in cycles] == [("gate", None)]

    ctx["approved"] = True
    result = machine.run(world, ctx)
    assert isinstance(result, Finished)
    assert [c.cycle for c in cycles] == [1, 1, 2]
    assert [c.outcome for c in cycles] == [None, "expect:sent", None]
    assert events == ["cycle", "cycle", "cycle"]


def test_callback_that_raises_ends_the_run_once() -> None:
    calls = 0

    def on_cycle(cycle: Cycle) -> None:
        nonlocal calls
        calls += 1
        raise RuntimeError("journal failed")

    machine = Machine("demo", states=[Form(), Sent()], poll=0)
    machine.on_cycle(on_cycle, suppress=False)
    with pytest.raises(CallbackFailed, match="on_cycle"):
        machine.run({"stage": "form"}, {})
    assert calls == 1
    with pytest.raises(MachineAlreadyRan):
        machine.run({"stage": "sent"}, {})


def test_max_cycles_reports_each_cycle_and_no_extra() -> None:
    class Rest(State):
        name = "rest"
        transitions = {"end": ""}

        def detect(self, world):
            return True

        def act(self, world, ctx):
            return Stay()

    class End(State):
        name = "end"
        final = True

        def detect(self, world):
            return False

    cycles: list[Cycle] = []
    machine = Machine(
        "demo", states=[Rest(), End()], max_acts_per_state=None, poll=0, max_cycles=3
    )
    with pytest.raises(Anomaly) as excinfo:
        machine.on_cycle(cycles.append)
        machine.run({}, {})
    assert excinfo.value.kind == "max_cycles"
    assert [c.cycle for c in cycles] == [1, 2, 3]


def test_no_callback_means_no_timing(monkeypatch) -> None:
    calls = 0
    original = time.perf_counter

    def counting() -> float:
        nonlocal calls
        calls += 1
        return original()

    monkeypatch.setattr(time, "perf_counter", counting)
    machine = Machine("demo", states=[Form(), Sent()], poll=0)
    result = machine.run({"stage": "form"}, {})
    assert isinstance(result, Finished)
    assert calls == 0

    cycles: list[Cycle] = []
    machine = Machine("demo", states=[Form(), Sent()], poll=0)
    machine.on_cycle(cycles.append)
    machine.run({"stage": "form"}, {})
    assert calls > 0
    assert len(cycles) == 2


class AsyncForm(AsyncState):
    name = "form"
    transitions = {"sent": "submit"}

    async def detect(self, world):
        return {"form shown": world["stage"] == "form"}

    async def act(self, world, ctx):
        world["stage"] = "sent"
        return Expect("sent")


class AsyncSent(AsyncState):
    name = "sent"
    final = True

    async def detect(self, world):
        return world["stage"] == "sent"


def test_async_cycles_are_awaited() -> None:
    cycles: list[Cycle] = []

    async def on_cycle(cycle: Cycle) -> None:
        await asyncio.sleep(0)
        cycles.append(cycle)

    machine = AsyncMachine("demo", states=[AsyncForm(), AsyncSent()], poll=0)
    machine.on_cycle(on_cycle)
    result = asyncio.run(machine.run({"stage": "form"}, {}))
    assert isinstance(result, Finished)
    assert [c.observed for c in cycles] == ["form", "sent"]
    assert [c.outcome for c in cycles] == ["expect:sent", None]
    assert set(cycles[0].detect_ms) == {"form", "sent"}


def test_async_unknown_anomaly_and_raising_detector_report() -> None:
    class AsyncBroken(AsyncState):
        name = "broken"
        transitions = {"sent": ""}

        async def detect(self, world):
            raise KeyError("missing")

        async def act(self, world, ctx):
            return Expect("sent")

    cycles: list[Cycle] = []

    async def on_cycle(cycle: Cycle) -> None:
        cycles.append(cycle)

    machine = AsyncMachine(
        "demo",
        states=[AsyncBroken(), AsyncForm(), AsyncSent()],
        unknown_grace_cycles=0,
        poll=0,
    )
    with pytest.raises(Anomaly) as excinfo:
        machine.on_cycle(on_cycle)
        asyncio.run(machine.run({"stage": "nowhere"}, {}))
    assert excinfo.value.kind == "unknown"
    assert len(cycles) == 1
    assert cycles[0].observed is None
    assert cycles[0].detector_errors == {"broken": "KeyError"}
    assert "missing" not in repr(cycles[0])


def test_async_callback_that_raises_ends_the_run_once() -> None:
    calls = 0

    async def on_cycle(cycle: Cycle) -> None:
        nonlocal calls
        calls += 1
        raise RuntimeError("journal failed")

    machine = AsyncMachine("demo", states=[AsyncForm(), AsyncSent()], poll=0)
    machine.on_cycle(on_cycle, suppress=False)
    with pytest.raises(CallbackFailed, match="on_cycle"):
        asyncio.run(machine.run({"stage": "form"}, {}))
    assert calls == 1


def test_async_no_callback_means_no_timing(monkeypatch) -> None:
    calls = 0
    original = time.perf_counter

    def counting() -> float:
        nonlocal calls
        calls += 1
        return original()

    monkeypatch.setattr(time, "perf_counter", counting)
    machine = AsyncMachine("demo", states=[AsyncForm(), AsyncSent()], poll=0)
    result = asyncio.run(machine.run({"stage": "form"}, {}))
    assert isinstance(result, Finished)
    assert calls == 0
