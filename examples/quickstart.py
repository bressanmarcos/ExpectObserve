"""Minimal ExpectObserve machine: loading, then ready."""

from typing import Any

from expect_observe import Expect, Machine, State


class Loading(State):
    """The spinner is up."""

    name = "loading"
    transitions = {"ready": "spinner gone"}

    def detect(self, page: dict[str, str]) -> bool:
        """Match while the page is loading."""
        return page["screen"] == "loading"

    def act(self, page: dict[str, str], ctx: dict[str, Any]) -> Expect:
        """Finish the load and expect ready."""
        page["screen"] = "ready"
        return Expect("ready")


class Ready(State):
    """The content is there."""

    name = "ready"
    final = True

    def detect(self, page: dict[str, str]) -> bool:
        """Match once the page is ready."""
        return page["screen"] == "ready"


machine = Machine("demo", states=[Loading(), Ready()])
print(machine.run({"screen": "loading"}, ctx={}, poll=0).state)
