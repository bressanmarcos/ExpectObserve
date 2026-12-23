"""Perpetual watch: a long-running machine with a resting state.

The machine needs no final state. It rests in ``idle`` with ``Stay``,
serves each job that appears, and stops cleanly through ``should_stop``
once the queue drains. Guards that bound a finite task are off
explicitly, because resting is the legitimate behavior here. The whole
watch is still a single run: one long ``run()`` bounded by
``should_stop``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from expect_observe import Evidence, Expect, Machine, State, Stay

if TYPE_CHECKING:
    from collections.abc import Callable


def main() -> None:
    """Serve the queued jobs, then stop from the resting state."""
    ctx: dict[str, Any] = {"jobs": ["first", "second"], "served": [], "drained": False}
    machine = build_machine(should_stop=lambda: ctx["drained"])
    stopped_in = machine.run(FakePage(), ctx)
    print(stopped_in.state)
    print(ctx["served"])


def build_machine(should_stop: Callable[[], bool]) -> Machine:
    """Build the watch machine: idle rests, serving works one job."""
    return Machine(
        "watch",
        states=[Idle(), Serving()],
        perpetual=True,
        max_acts_per_state=None,
        poll=0,
        max_cycles=None,
        should_stop=should_stop,
    )


class Idle(State):
    """No job is on screen: the resting state."""

    name = "idle"
    label = "Idle"
    checks = ("no job on screen",)
    transitions = {"serving": "job arrived"}
    timeout = None

    def detect(self, page: FakePage) -> Evidence:
        """Match while no job shows."""
        return {"no job on screen": page.screen == "idle"}

    def act(self, page: FakePage, ctx: dict[str, Any]) -> Expect | Stay:
        """Take the next job, or note that the queue drained."""
        if ctx["jobs"]:
            page.screen = "serving"
            return Expect("serving")
        ctx["drained"] = True
        return Stay()


class Serving(State):
    """A job is on screen and being worked."""

    name = "serving"
    label = "Serving"
    checks = ("job on screen",)
    transitions = {"idle": "job done"}
    timeout = None

    def detect(self, page: FakePage) -> Evidence:
        """Match while a job shows."""
        return {"job on screen": page.screen == "serving"}

    def act(self, page: FakePage, ctx: dict[str, Any]) -> Expect:
        """Serve one job and expect to rest again."""
        ctx["served"].append(ctx["jobs"].pop(0))
        page.screen = "idle"
        return Expect("idle")


class FakePage:
    """Stand-in for a watched page, idle or showing one job."""

    def __init__(self) -> None:
        """Start idle, with no job on screen."""
        self.screen = "idle"


if __name__ == "__main__":
    main()
