"""Priority: ordering only, highest wins, crossing dispenses edges."""

import asyncio
from typing import Any

import pytest

from expect_observe import (
    Anomaly,
    AsyncMachine,
    AsyncState,
    Expect,
    Machine,
    Outcome,
    State,
)


class Working(State):
    """A state that still matches beside a higher-priority state."""

    name = "working"
    transitions = {"done": "finished"}

    def detect(self, world: dict[str, Any]) -> bool:
        return world["phase"] == "working"

    def act(self, world: dict[str, Any], ctx: Any) -> Expect:
        world["phase"] = "done"
        return Expect("done")


class HigherPriority(State):
    """Higher-priority state; finishing expects nothing."""

    name = "higher_priority"
    priority = 10

    def detect(self, world: dict[str, Any]) -> bool:
        return world["interrupt"]

    def act(self, world: dict[str, Any], ctx: Any) -> Outcome:
        world["interrupt"] = False
        return None


class Done(State):
    name = "done"
    final = True

    def detect(self, world: dict[str, Any]) -> bool:
        return world["phase"] == "done"


def test_higher_priority_wins_over_state_matching_beside_it() -> None:
    """Both detects match; higher priority is the observed state."""
    machine = Machine("job", states=[Working(), HigherPriority(), Done()], poll=0)
    world = {"phase": "working", "interrupt": True}
    assert machine.matched(world) == ["working", "higher_priority"]
    assert machine.observe(world) == "higher_priority"
    result = machine.run(world, ctx={})
    assert result.state == "done"
    assert world["interrupt"] is False


def test_priority_wins_before_history_and_expectation() -> None:
    """Expectation does not keep higher priority from interrupting."""
    machine = Machine("job", states=[Working(), HigherPriority(), Done()], poll=0)
    world = {"phase": "working", "interrupt": True}
    observed = machine.observe(world, last="working", expected="working")
    assert observed == "higher_priority"


def test_higher_priority_wins_and_equal_priority_stays_ambiguous() -> None:
    """Only the highest priority stays; equals need other proof."""

    class HighestPriority(HigherPriority):
        name = "highest_priority"
        priority = 20

    machine = Machine(
        "job", states=[Working(), HigherPriority(), HighestPriority(), Done()], poll=0
    )
    world = {"phase": "working", "interrupt": True}
    assert machine.observe(world) == "highest_priority"

    class EqualPriority(HigherPriority):
        name = "equal_priority"

    tied = Machine(
        "job", states=[Working(), HigherPriority(), EqualPriority(), Done()], poll=0
    )
    with pytest.raises(Anomaly) as raised:
        tied.observe(world)
    assert raised.value.kind == "ambiguous"


def test_strict_needs_no_edge_across_priority() -> None:
    """Working expects done, priority interrupts, then it finishes."""

    class StrictWorking(Working):
        def act(self, world: dict[str, Any], ctx: Any) -> Expect:
            if not world["interrupt_shown"]:
                world["interrupt"] = True
                world["interrupt_shown"] = True
                return Expect("done")
            world["phase"] = "done"
            return Expect("done")

    machine = Machine(
        "job", states=[StrictWorking(), HigherPriority(), Done()], mode="strict", poll=0
    )
    world = {"phase": "working", "interrupt": False, "interrupt_shown": False}
    result = machine.run(world, ctx={})
    assert result.state == "done"
    declared, dynamic = machine.edges()
    assert ("working", "higher_priority") not in declared | dynamic
    assert ("higher_priority", "working") not in declared | dynamic


def test_strict_higher_priority_expecting_return_needs_no_edge() -> None:
    """Expect(previous) across priority is intention, not contract."""

    class ReturningHigherPriority(HigherPriority):
        def act(self, world: dict[str, Any], ctx: Any) -> Expect:
            world["interrupt"] = False
            return Expect("working")

    machine = Machine(
        "job",
        states=[Working(), ReturningHigherPriority(), Done()],
        mode="strict",
        poll=0,
    )
    world = {"phase": "working", "interrupt": True}
    assert machine.run(world, ctx={}).state == "done"


def test_strict_expecting_higher_priority_needs_no_edge() -> None:
    """Expect(higher_priority) is permitted by crossing priority."""

    class ExpectingWorking(Working):
        def act(self, world: dict[str, Any], ctx: Any) -> Expect:
            if world["interrupt"]:
                return Expect("higher_priority")
            world["phase"] = "done"
            return Expect("done")

    machine = Machine(
        "job",
        states=[ExpectingWorking(), HigherPriority(), Done()],
        mode="strict",
        poll=0,
    )
    world = {"phase": "working", "interrupt": True}
    assert machine.run(world, ctx={}).state == "done"


def test_diagrams_draw_higher_priority_as_dashed_side_node() -> None:
    """No edge to every state; the priority is named in each format."""
    machine = Machine("job", states=[Working(), HigherPriority(), Done()], poll=0)
    machine.run({"phase": "working", "interrupt": True}, ctx={})

    mermaid = machine.to_mermaid()
    assert "class higher_priority priority" in mermaid
    assert "note right of higher_priority: priority 10" in mermaid
    assert "working --> higher_priority" not in mermaid
    assert "higher_priority --> working" not in mermaid
    assert "dynamic" not in mermaid

    dot = machine.to_dot()
    assert "higher_priority [shape=box, style=dashed" in dot
    assert "(priority 10)" in dot
    assert "working -> higher_priority" not in dot
    assert "higher_priority -> working" not in dot

    svg = machine.to_svg()
    assert "priority 10" in svg
    assert 'stroke-dasharray="6,4"' in svg


@pytest.mark.parametrize("bad", [True, 1.5, "10", None])
def test_invalid_priority_is_rejected_at_construction(bad: Any) -> None:
    """Priority is an integer, nothing else. Sign is free."""

    class InvalidPriority(HigherPriority):
        priority = bad

    with pytest.raises(ValueError, match="priority must be an integer"):
        Machine("job", states=[Working(), InvalidPriority(), Done()], poll=0)


def test_negative_priority_loses_to_the_default() -> None:
    """A background state below zero loses to a default match."""

    class Background(Working):
        name = "background"
        priority = -1

    machine = Machine("job", states=[Background(), Working(), Done()], poll=0)
    world = {"phase": "working", "interrupt": False}
    assert machine.observe(world) == "working"


def test_shifting_every_priority_changes_nothing() -> None:
    """Zero is not special: relative order is the whole meaning."""

    class ShiftedWorking(Working):
        name = "working"
        priority = -10

    class ShiftedHigherPriority(HigherPriority):
        name = "higher_priority"
        priority = -9

    class ShiftedDone(Done):
        name = "done"
        priority = -10

    machine = Machine(
        "job",
        states=[ShiftedWorking(), ShiftedHigherPriority(), ShiftedDone()],
        mode="strict",
        poll=0,
    )
    world = {"phase": "working", "interrupt": True}
    assert machine.observe(world) == "higher_priority"
    assert machine.run(world, ctx={}).state == "done"
    declared, dynamic = machine.edges()
    assert ("working", "higher_priority") not in declared | dynamic
    assert ("higher_priority", "working") not in declared | dynamic
    assert "class higher_priority priority" in machine.to_mermaid()
    assert "priority -9" in machine.to_mermaid()
    assert "priority -10" in machine.to_svg()


def test_strict_equal_priority_still_needs_a_declared_edge() -> None:
    """Equal priority keeps the declared-edge contract."""

    class Surprise(State):
        name = "surprise"
        priority = 10

        def detect(self, world: dict[str, Any]) -> bool:
            return world["phase"] == "surprise"

        def act(self, world: dict[str, Any], ctx: Any) -> Outcome:
            return None

    class JumpingHigherPriority(HigherPriority):
        def act(self, world: dict[str, Any], ctx: Any) -> Expect:
            world["interrupt"] = False
            world["phase"] = "surprise"
            return Expect("surprise")

    machine = Machine(
        "job",
        states=[Working(), JumpingHigherPriority(), Surprise(), Done()],
        mode="strict",
        poll=0,
    )
    world = {"phase": "working", "interrupt": True}
    with pytest.raises(Anomaly) as raised:
        machine.run(world, ctx={})
    assert raised.value.kind == "undeclared"


def test_async_higher_priority_wins_the_tie() -> None:
    """The async twin decides through the same core."""

    class AsyncWorking(AsyncState):
        name = "working"
        transitions = {"done": "finished"}

        async def detect(self, world: dict[str, Any]) -> bool:
            return world["phase"] == "working"

        async def act(self, world: dict[str, Any], ctx: Any) -> Expect:
            world["phase"] = "done"
            return Expect("done")

    class AsyncHigherPriority(AsyncState):
        name = "higher_priority"
        priority = 10

        async def detect(self, world: dict[str, Any]) -> bool:
            return world["interrupt"]

        async def act(self, world: dict[str, Any], ctx: Any) -> None:
            world["interrupt"] = False
            return None

    class AsyncDone(AsyncState):
        name = "done"
        final = True

        async def detect(self, world: dict[str, Any]) -> bool:
            return world["phase"] == "done"

    machine = AsyncMachine(
        "job",
        states=[AsyncWorking(), AsyncHigherPriority(), AsyncDone()],
        mode="strict",
        poll=0,
    )
    world = {"phase": "working", "interrupt": True}
    result = asyncio.run(machine.run(world, ctx={}))
    assert result.state == "done"
    assert world["interrupt"] is False
