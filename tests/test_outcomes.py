"""Outcomes: None, Stay sugar, multi-target Expect, strict reality."""

import asyncio
from typing import Any, cast

import pytest

from expect_observe import (
    Anomaly,
    AsyncMachine,
    AsyncState,
    Expect,
    Machine,
    Outcome,
    State,
    Stay,
)


def outcome_state(
    state_name: str,
    outcome: Outcome,
    *,
    transitions: dict[str, str] | None = None,
) -> type[State]:
    """Build a state matching its name in the world dict."""

    class OutcomeState(State):
        name = state_name

        def detect(self, world: dict[str, str]) -> bool:
            return world["screen"] == state_name

        def act(self, world: dict[str, str], ctx: Any) -> Outcome:
            world["screen"] = ctx["next"]
            return outcome

    OutcomeState.transitions = transitions or {}
    return OutcomeState


def final_state(state_name: str) -> type[State]:
    """Build a final state matching its name in the world dict."""

    class FinalState(State):
        name = state_name
        final = True

        def detect(self, world: dict[str, str]) -> bool:
            return world["screen"] == state_name

    return FinalState


def run_machine(
    outcome: Outcome,
    next_screen: str,
    *,
    mode: str = "strict",
    transitions: dict[str, str] | None = None,
) -> Machine:
    """Run a two-state machine from ``start`` to ``next_screen``."""
    machine = Machine(
        "outcomes",
        states=[
            outcome_state("start", outcome, transitions=transitions)(),
            final_state("inbox")(),
            final_state("error")(),
            final_state("surprise")(),
        ],
        mode=cast("Any", mode),
        poll=0,
    )
    machine.run({"screen": "start"}, ctx={"next": next_screen})
    return machine


def test_expect_multiple_targets_and_or_operator() -> None:
    """Branch expectation is a set, however it is written."""
    assert Expect("inbox", "error").targets == ("inbox", "error")
    assert Expect("inbox") | Expect("error") == Expect("inbox", "error")
    assert Expect("inbox", "inbox").targets == ("inbox",)
    assert Expect("inbox").target == "inbox"
    with pytest.raises(ValueError, match="at least one"):
        Expect()
    with pytest.raises(TypeError):
        Expect("inbox") | cast("Any", "error")


def test_none_accepts_any_destination_in_strict() -> None:
    """No return expects nothing, so strict accepts a surprise."""
    machine = run_machine(None, "surprise")
    assert machine.observed[("start", "surprise")]["dynamic"]


def test_stay_is_expect_current_with_self_edge() -> None:
    """Stay biases the tie-break and draws its self-edge."""
    machine = run_machine(Stay(), "inbox", transitions={"inbox": "branch"})
    assert "start --> start : stay" in machine.to_mermaid()
    assert ("start", "start") in machine.edges()[0]


def test_stay_tie_break_favors_current_state() -> None:
    """Expectation of permanence wins an ambiguous observation."""

    class Waiting(State):
        name = "waiting"
        transitions = {"ready": ""}

        def detect(self, world: dict[str, bool]) -> bool:
            return world["waiting"]

        def act(self, world: dict[str, bool], ctx: Any) -> Outcome:
            world["ready"] = True
            if ctx["cycles"]:
                ctx["cycles"] -= 1
                return Stay()
            world["waiting"] = False
            return Expect("ready")

    class Ready(State):
        name = "ready"
        final = True

        def detect(self, world: dict[str, bool]) -> bool:
            return world["ready"]

    machine = Machine("stay", states=[Waiting(), Ready()], mode="strict", poll=0)
    result = machine.run({"waiting": True, "ready": False}, ctx={"cycles": 1})
    assert result.state == "ready"


def test_multi_expect_branch_confirms_either_destination() -> None:
    """Either branch destination confirms, declared in transitions."""
    for destination in ("inbox", "error"):
        machine = run_machine(
            Expect("inbox") | Expect("error"),
            destination,
            transitions={"inbox": "ok", "error": "rejected"},
        )
        assert (("start", destination)) in machine.edges()[0]


def test_strict_observed_outside_expected_and_declared() -> None:
    """Reality outside expectation and graph is undeclared."""
    with pytest.raises(Anomaly) as excinfo:
        run_machine(
            Expect("inbox", "error"),
            "surprise",
            transitions={"inbox": "ok", "error": "rejected"},
        )
    assert excinfo.value.kind == "undeclared"


def test_strict_declared_branch_without_confirmation_is_accepted() -> None:
    """A declared destination passes even when not expected."""
    run_machine(
        Expect("inbox"),
        "error",
        transitions={"inbox": "ok", "error": "rejected"},
    )


def test_strict_stay_leaving_for_undeclared_is_anomaly() -> None:
    """Stay contracts destinations like Expect(current) does."""
    with pytest.raises(Anomaly) as excinfo:
        run_machine(Stay(), "surprise", transitions={"inbox": "branch"})
    assert excinfo.value.kind == "undeclared"


def test_strict_expect_undeclared_target_rejected_at_act() -> None:
    """Naming an undeclared destination fails in strict mode."""
    with pytest.raises(Anomaly) as excinfo:
        run_machine(Expect("inbox", "error"), "inbox", transitions={"inbox": ""})
    assert excinfo.value.kind == "undeclared"


def test_lenient_records_dynamic_and_follows() -> None:
    """Lenient learns the new path instead of raising."""
    machine = run_machine(
        Expect("inbox"),
        "surprise",
        mode="lenient",
        transitions={"inbox": "ok"},
    )
    assert machine.observed[("start", "surprise")]["dynamic"]
    assert "start --> surprise : dynamic" in machine.to_mermaid()


def test_invalid_outcome_is_type_error() -> None:
    """Anything outside the outcome set is a programming error."""
    with pytest.raises(TypeError, match="Expect, Stay, or None"):
        run_machine(cast("Any", "inbox"), "inbox")


def test_async_none_and_multi_expect() -> None:
    """The async loop shares the same outcome semantics."""

    class Start(AsyncState):
        name = "start"
        transitions = {"inbox": "ok", "error": "rejected"}

        async def detect(self, world: dict[str, str]) -> bool:
            return world["screen"] == "start"

        async def act(self, world: dict[str, str], ctx: Any) -> Outcome:
            world["screen"] = "error"
            return Expect("inbox") | Expect("error")

    class Error(AsyncState):
        name = "error"
        final = True

        async def detect(self, world: dict[str, str]) -> bool:
            return world["screen"] == "error"

    class Inbox(AsyncState):
        name = "inbox"
        final = True

        async def detect(self, world: dict[str, str]) -> bool:
            return world["screen"] == "inbox"

    machine = AsyncMachine(
        "async-outcomes", states=[Start(), Inbox(), Error()], mode="strict", poll=0
    )
    result = asyncio.run(machine.run({"screen": "start"}, ctx={}))
    assert result.state == "error"
