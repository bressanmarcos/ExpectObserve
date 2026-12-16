"""Priority: ordering only, overlay wins, crossing dispenses edges."""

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


class Page(State):
    """A screen that still matches underneath the modal."""

    name = "page"
    transitions = {"done": "finished"}

    def detect(self, world: dict[str, Any]) -> bool:
        return world["screen"] == "page"

    def act(self, world: dict[str, Any], ctx: Any) -> Expect:
        world["screen"] = "done"
        return Expect("done")


class CookieBanner(State):
    """Modal over any page, closing expects nothing."""

    name = "cookie_banner"
    priority = 10

    def detect(self, world: dict[str, Any]) -> bool:
        return world["banner"]

    def act(self, world: dict[str, Any], ctx: Any) -> Outcome:
        world["banner"] = False
        return None


class Done(State):
    name = "done"
    final = True

    def detect(self, world: dict[str, Any]) -> bool:
        return world["screen"] == "done"


def test_modal_wins_over_page_matching_underneath() -> None:
    """Both detects match; the overlay is the observed state."""
    machine = Machine("shop", states=[Page(), CookieBanner(), Done()])
    world = {"screen": "page", "banner": True}
    assert machine.candidates(world) == ["page", "cookie_banner"]
    assert machine.observe(world) == "cookie_banner"
    result = machine.run(world, ctx={}, poll=0)
    assert result.state == "done"
    assert world["banner"] is False


def test_priority_wins_before_history_and_expectation() -> None:
    """Expecting the page does not keep the modal from interrupting."""
    machine = Machine("shop", states=[Page(), CookieBanner(), Done()])
    world = {"screen": "page", "banner": True}
    observed = machine.observe(world, last="page", expected="page")
    assert observed == "cookie_banner"


def test_higher_priority_wins_and_equal_priority_stays_ambiguous() -> None:
    """Only the top tier stays in the tie; equals need other proof."""

    class LanguageModal(CookieBanner):
        name = "language_modal"
        priority = 20

    machine = Machine("shop", states=[Page(), CookieBanner(), LanguageModal(), Done()])
    world = {"screen": "page", "banner": True}
    assert machine.observe(world) == "language_modal"

    class TwinBanner(CookieBanner):
        name = "twin_banner"

    tied = Machine("shop", states=[Page(), CookieBanner(), TwinBanner(), Done()])
    with pytest.raises(Anomaly) as raised:
        tied.observe(world)
    assert raised.value.kind == "ambiguous"


def test_strict_needs_no_edge_into_or_out_of_overlay() -> None:
    """Page expects done, modal interrupts, closes, page finishes."""

    class StrictPage(Page):
        def act(self, world: dict[str, Any], ctx: Any) -> Expect:
            if not world["banner_shown"]:
                world["banner"] = True
                world["banner_shown"] = True
                return Expect("done")
            world["screen"] = "done"
            return Expect("done")

    machine = Machine(
        "shop", states=[StrictPage(), CookieBanner(), Done()], mode="strict"
    )
    world = {"screen": "page", "banner": False, "banner_shown": False}
    result = machine.run(world, ctx={}, poll=0)
    assert result.state == "done"
    declared, dynamic = machine.edges()
    assert ("page", "cookie_banner") not in declared | dynamic
    assert ("cookie_banner", "page") not in declared | dynamic


def test_strict_overlay_expecting_return_needs_no_edge() -> None:
    """Expect(previous) from the overlay is intention, not contract."""

    class ReturningBanner(CookieBanner):
        def act(self, world: dict[str, Any], ctx: Any) -> Expect:
            world["banner"] = False
            return Expect("page")

    machine = Machine("shop", states=[Page(), ReturningBanner(), Done()], mode="strict")
    world = {"screen": "page", "banner": True}
    assert machine.run(world, ctx={}, poll=0).state == "done"


def test_strict_expecting_the_overlay_needs_no_edge() -> None:
    """Expect(cookie_banner) from a page is permitted by priority."""

    class ExpectingPage(Page):
        def act(self, world: dict[str, Any], ctx: Any) -> Expect:
            if world["banner"]:
                return Expect("cookie_banner")
            world["screen"] = "done"
            return Expect("done")

    machine = Machine(
        "shop", states=[ExpectingPage(), CookieBanner(), Done()], mode="strict"
    )
    world = {"screen": "page", "banner": True}
    assert machine.run(world, ctx={}, poll=0).state == "done"


def test_diagrams_draw_overlay_as_dashed_side_node() -> None:
    """No edge to every state; the priority is named in each format."""
    machine = Machine("shop", states=[Page(), CookieBanner(), Done()])
    machine.run({"screen": "page", "banner": True}, ctx={}, poll=0)

    mermaid = machine.to_mermaid()
    assert "class cookie_banner priority" in mermaid
    assert "note right of cookie_banner: priority 10" in mermaid
    assert "page --> cookie_banner" not in mermaid
    assert "cookie_banner --> page" not in mermaid
    assert "dynamic" not in mermaid

    dot = machine.to_dot()
    assert "cookie_banner [shape=box, style=dashed" in dot
    assert "(priority 10)" in dot
    assert "page -> cookie_banner" not in dot
    assert "cookie_banner -> page" not in dot

    svg = machine.to_svg()
    assert "priority 10" in svg
    assert 'stroke-dasharray="6,4"' in svg


@pytest.mark.parametrize("bad", [True, 1.5, "10", None])
def test_invalid_priority_is_rejected_at_construction(bad: Any) -> None:
    """Priority is an integer, nothing else. Sign is free."""

    class BadBanner(CookieBanner):
        priority = bad

    with pytest.raises(ValueError, match="priority must be an integer"):
        Machine("shop", states=[Page(), BadBanner(), Done()])


def test_negative_priority_loses_to_the_default() -> None:
    """A background state below zero loses to a default match."""

    class Background(Page):
        name = "background"
        priority = -1

    machine = Machine("shop", states=[Background(), Page(), Done()])
    world = {"screen": "page", "banner": False}
    assert machine.observe(world) == "page"


def test_shifting_every_priority_changes_nothing() -> None:
    """Zero is not special: relative order is the whole meaning."""

    class ShiftedPage(Page):
        priority = -10

    class ShiftedBanner(CookieBanner):
        priority = -9

    class ShiftedDone(Done):
        priority = -10

    machine = Machine(
        "shop",
        states=[ShiftedPage(), ShiftedBanner(), ShiftedDone()],
        mode="strict",
    )
    world = {"screen": "page", "banner": True}
    assert machine.observe(world) == "cookie_banner"
    assert machine.run(world, ctx={}, poll=0).state == "done"
    declared, dynamic = machine.edges()
    assert ("page", "cookie_banner") not in declared | dynamic
    assert ("cookie_banner", "page") not in declared | dynamic
    assert "class cookie_banner priority" in machine.to_mermaid()
    assert "priority -9" in machine.to_mermaid()
    assert "priority -10" in machine.to_svg()


def test_strict_same_level_still_needs_a_declared_edge() -> None:
    """Equal priority is one level, crossing is what dispenses."""

    class Surprise(State):
        name = "surprise"
        priority = 10

        def detect(self, world: dict[str, Any]) -> bool:
            return world["screen"] == "surprise"

        def act(self, world: dict[str, Any], ctx: Any) -> Outcome:
            return None

    class JumpingBanner(CookieBanner):
        def act(self, world: dict[str, Any], ctx: Any) -> Expect:
            world["banner"] = False
            world["screen"] = "surprise"
            return Expect("surprise")

    machine = Machine(
        "shop",
        states=[Page(), JumpingBanner(), Surprise(), Done()],
        mode="strict",
    )
    world = {"screen": "page", "banner": True}
    with pytest.raises(Anomaly) as raised:
        machine.run(world, ctx={}, poll=0)
    assert raised.value.kind == "undeclared"


def test_async_overlay_wins_the_tie() -> None:
    """The async twin decides through the same core."""

    class AsyncPage(AsyncState):
        name = "page"
        transitions = {"done": "finished"}

        async def detect(self, world: dict[str, Any]) -> bool:
            return world["screen"] == "page"

        async def act(self, world: dict[str, Any], ctx: Any) -> Expect:
            world["screen"] = "done"
            return Expect("done")

    class AsyncBanner(AsyncState):
        name = "cookie_banner"
        priority = 10

        async def detect(self, world: dict[str, Any]) -> bool:
            return world["banner"]

        async def act(self, world: dict[str, Any], ctx: Any) -> None:
            world["banner"] = False
            return None

    class AsyncDone(AsyncState):
        name = "done"
        final = True

        async def detect(self, world: dict[str, Any]) -> bool:
            return world["screen"] == "done"

    machine = AsyncMachine(
        "shop", states=[AsyncPage(), AsyncBanner(), AsyncDone()], mode="strict"
    )
    world = {"screen": "page", "banner": True}
    result = asyncio.run(machine.run(world, ctx={}, poll=0))
    assert result.state == "done"
    assert world["banner"] is False
