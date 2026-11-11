"""State instances carrying dependencies through ``self``.

A state instance keeps what its ``__init__`` received: ``detect()``
and ``act()`` read the dependency from ``self``, with no
``staticmethod`` and no run data smuggled through ``ctx``. A machine
carries one job, so a second job builds a fresh machine from the
builder: the dependency is shared, the state instances and their
per-job fields start clean.
"""

from __future__ import annotations

from typing import Any

from expect_observe import Expect, Machine, State


def main() -> None:
    """Run two fresh machines and print what each run confirmed."""
    heater = HeaterClient(target_celsius=80)
    world = {"screen": "cold"}
    print(build_machine(heater).run(world, ctx={}, poll=0).state)
    world["screen"] = "cold"
    print(build_machine(heater).run(world, ctx={}, poll=0).state)


def build_machine(heater: HeaterClient) -> Machine:
    """Build a machine whose states hold an injected heater client."""
    return Machine("kettle", states=[Heating(heater), Hot()])


class Heating(State):
    """Warm the world until the injected target is observed."""

    name = "heating"
    transitions = {"hot": ""}

    def __init__(self, client: HeaterClient) -> None:
        """Keep the client and the per-job reading count."""
        self.client = client
        self.readings = 0

    def detect(self, world: dict[str, Any]) -> bool:
        """Match while the world is below the target."""
        return world["screen"] == "cold"

    def act(self, world: dict[str, Any], ctx: dict[str, Any]) -> Expect:
        """Heat through the injected client, expect hot."""
        self.readings += 1
        self.client.heat(world)
        return Expect("hot")


class Hot(State):
    """The target temperature, confirmed by observation."""

    name = "hot"
    final = True

    def detect(self, world: dict[str, Any]) -> bool:
        """Match once the world reports the target reached."""
        return world["screen"] == "hot"


class HeaterClient:
    """Stand-in for a hardware or API client a state depends on."""

    def __init__(self, target_celsius: int) -> None:
        """Remember the target the states were configured with."""
        self.target_celsius = target_celsius

    def heat(self, world: dict[str, Any]) -> None:
        """Bring the fake world to the target."""
        world["screen"] = "hot"


if __name__ == "__main__":
    main()
