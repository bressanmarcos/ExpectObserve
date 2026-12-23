"""Wildcard transitions: generic permission, named intent."""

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
    get_runtime,
)


def screen_state(
    state_name: str,
    outcome: Outcome,
    *,
    transitions: dict[str, str] | None = None,
) -> type[State]:
    """Build a state matching its name in the world dict."""

    class ScreenState(State):
        name = state_name

        def detect(self, world: dict[str, str]) -> bool:
            return world["screen"] == state_name

        def act(self, world: dict[str, str], ctx: Any) -> Outcome:
            world["screen"] = ctx["next"]
            return outcome

    ScreenState.transitions = transitions or {}
    return ScreenState


def final_state(state_name: str) -> type[State]:
    """Build a final state matching its name in the world dict."""

    class FinalState(State):
        name = state_name
        final = True

        def detect(self, world: dict[str, str]) -> bool:
            return world["screen"] == state_name

    return FinalState


def test_popup_returns_to_previous_in_strict_with_wildcard() -> None:
    """Expect(runtime.previous) needs no edge per interrupted state."""
    for origin in ("login", "settings"):

        class Origin(State):
            name = origin
            transitions = {"inbox": "signed in", "banner": "banner opened"}

            def detect(self, world):
                return world["screen"] == self.name and not world["banner"]

            def act(self, world, ctx):
                if not world["banner_shown"]:
                    world["banner"] = True
                    world["banner_shown"] = True
                    return Expect("inbox")
                world["screen"] = "inbox"
                return Expect("inbox")

        class Banner(State):
            name = "banner"
            transitions = {"*": "close"}
            expected_previous = origin

            def detect(self, world):
                return world["banner"]

            def act(self, world, ctx):
                runtime = get_runtime()
                assert runtime.previous == self.expected_previous
                world["banner"] = False
                return Expect(runtime.previous)

        machine = Machine(
            "popup",
            states=[Origin(), Banner(), final_state("inbox")()],
            mode="strict",
            poll=0,
        )
        world = {"screen": origin, "banner": False, "banner_shown": False}
        assert machine.run(world, ctx={}).state == "inbox"
        assert not machine.observed[("banner", origin)]["dynamic"]
        assert "banner -.-> banner_any : close" in machine.to_mermaid()
        assert f"banner --> {origin}" not in machine.to_mermaid()


def test_strict_observation_covered_by_wildcard() -> None:
    """Reality outside the expectation passes under generic permission."""
    machine = Machine(
        "wildcard",
        states=[
            screen_state("start", Expect("inbox"), transitions={"*": "anywhere"})(),
            final_state("inbox")(),
            final_state("surprise")(),
        ],
        mode="strict",
        poll=0,
    )
    result = machine.run({"screen": "start"}, ctx={"next": "surprise"})
    assert result.state == "surprise"
    assert not machine.observed[("start", "surprise")]["dynamic"]
    declared, dynamic = machine.edges()
    assert ("start", "*") not in declared
    assert ("start", "surprise") not in declared
    assert not dynamic


def test_expectation_still_breaks_ties_under_wildcard() -> None:
    """Permission is generic; Expect is the intent that disambiguates."""

    class Start(State):
        name = "start"
        transitions = {"*": "anywhere"}

        def detect(self, world):
            return world["screen"] == "start"

        def act(self, world, ctx):
            world["inbox"] = True
            world["error"] = True
            return Expect("inbox")

    class Inbox(State):
        name = "inbox"
        final = True

        def detect(self, world):
            return world["inbox"]

    class Error(State):
        name = "error"
        final = True

        def detect(self, world):
            return world["error"]

    machine = Machine("tie", states=[Start(), Inbox(), Error()], mode="strict", poll=0)
    world = {"screen": "start", "inbox": False, "error": False}
    assert machine.run(world, ctx={}).state == "inbox"


def test_named_label_wins_over_wildcard_in_diagrams() -> None:
    """A named transition keeps its label beside the generic edge."""
    machine = Machine(
        "labels",
        states=[
            screen_state(
                "start",
                Expect("inbox"),
                transitions={"inbox": "specific", "*": "close"},
            )(),
            final_state("inbox")(),
            final_state("error")(),
        ],
        mode="strict",
        poll=0,
    )
    machine.run({"screen": "start"}, ctx={"next": "inbox"})
    mermaid = machine.to_mermaid()
    assert "start --> inbox : specific" in mermaid
    assert 'state "any state" as start_any' in mermaid
    assert "start -.-> start_any : close" in mermaid
    assert "start --> error" not in mermaid
    dot = machine.to_dot()
    assert 'start -> inbox [label="specific"];' in dot
    assert 'label="any state"' in dot
    assert 'start -> start_any [style=dashed, label="close"];' in dot
    svg = machine.to_svg()
    assert ">specific<" in svg
    assert ">close<" in svg
    assert ">any state<" in svg
    assert ("start", "inbox") in machine.edges()[0]


@pytest.mark.parametrize("target", ["missing", "*"])
def test_strict_wildcard_rejects_unknown_expected_name(target: str) -> None:
    """Generic permission covers valid states, never invented names."""
    machine = Machine(
        "invalid",
        states=[
            screen_state("start", Expect(target), transitions={"*": "anywhere"})(),
            final_state("inbox")(),
        ],
        mode="strict",
        poll=0,
    )
    with pytest.raises(Anomaly) as excinfo:
        machine.run({"screen": "start"}, ctx={"next": "inbox"})
    assert excinfo.value.kind == "undeclared"
    assert "not a state in this machine" in excinfo.value.detail


def test_wildcard_name_is_reserved_and_unknown_targets_rejected() -> None:
    """The wildcard is accepted; a state or target typo is not."""

    class Reserved(State):
        name = "*"
        final = True

        def detect(self, world):
            return True

    with pytest.raises(ValueError, match="reserved"):
        Machine("reserved", states=[Reserved()], poll=0)

    class Typo(State):
        name = "typo"
        transitions = {"nowhere": ""}

        def detect(self, world):
            return True

    with pytest.raises(ValueError, match="unknown state"):
        Machine("typo", states=[Typo(), final_state("inbox")()], poll=0)


def test_lenient_is_unchanged() -> None:
    """Lenient still learns undeclared paths and raises nothing."""
    machine = Machine(
        "lenient",
        states=[
            screen_state("start", Expect("missing"), transitions={"inbox": "ok"})(),
            final_state("inbox")(),
            final_state("surprise")(),
        ],
        mode="lenient",
        poll=0,
    )
    result = machine.run({"screen": "start"}, ctx={"next": "surprise"})
    assert result.state == "surprise"
    assert machine.observed[("start", "surprise")]["dynamic"]
    assert "start --> surprise : dynamic" in machine.to_mermaid()


def test_async_wildcard_in_strict() -> None:
    """The async loop shares the wildcard contract."""

    class Start(AsyncState):
        name = "start"
        transitions = {"*": "anywhere"}

        async def detect(self, world):
            return world["screen"] == "start"

        async def act(self, world, ctx) -> Outcome:
            world["screen"] = "surprise"
            return Expect("inbox")

    class Inbox(AsyncState):
        name = "inbox"
        final = True

        async def detect(self, world):
            return world["screen"] == "inbox"

    class Surprise(AsyncState):
        name = "surprise"
        final = True

        async def detect(self, world):
            return world["screen"] == "surprise"

    machine = AsyncMachine(
        "async-wildcard",
        states=[Start(), Inbox(), Surprise()],
        mode=cast("Any", "strict"),
        poll=0,
    )
    result = asyncio.run(machine.run({"screen": "start"}, ctx={}))
    assert result.state == "surprise"
    assert not machine.observed[("start", "surprise")]["dynamic"]
