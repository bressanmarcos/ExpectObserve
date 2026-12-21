"""Supervisory layer for a vacuum robot, observed instead of assumed.

The probabilistic layer (localization, sensor fusion) stays outside.
Here every state is discrete evidence read back from the hardware:
on the dock, brushes running, heading home, error flag set.
"""

from __future__ import annotations

from typing import Any

from expect_observe import Evidence, Expect, Machine, State, Stay


def main() -> None:
    """Run one clean cycle on a fake robot and print the outcome."""
    robot = FakeRobot()
    print(build_machine().run(robot, ctx={}).state)
    print(robot.commands)


def build_machine() -> Machine:
    """Build the supervisor: docked, cleaning, returning, charging, stuck."""
    return Machine(
        "vacuum_supervisor",
        states=[Docked(), Cleaning(), Returning(), Charging(), Stuck()],
        mode="strict",
        poll=0,
    )


class Docked(State):
    """On the dock, not charging, no error."""

    name = "docked"
    label = "Docked"
    checks = ("on dock", "not charging", "no error")
    transitions = {"cleaning": "start command confirmed by brushes"}

    def detect(self, robot: FakeRobot) -> Evidence:
        """Match the docked evidence read from the hardware."""
        return {
            "on dock": robot.on_dock,
            "not charging": not robot.charging,
            "no error": not robot.error,
        }

    def act(self, robot: FakeRobot, ctx: dict[str, Any]) -> Expect:
        """Start cleaning and expect the brushes to confirm it."""
        robot.start_cleaning()
        return Expect("cleaning")


class Cleaning(State):
    """Off the dock with the brushes running."""

    name = "cleaning"
    label = "Cleaning"
    checks = ("off dock", "brushes running", "no error")
    transitions = {
        "returning": "battery low, sent home",
        "stuck": "error flag",
    }

    def detect(self, robot: FakeRobot) -> Evidence:
        """Match the cleaning evidence read from the hardware."""
        return {
            "off dock": not robot.on_dock,
            "brushes running": robot.brushes,
            "no error": not robot.error,
        }

    def act(self, robot: FakeRobot, ctx: dict[str, Any]) -> Expect | Stay:
        """Keep cleaning, or head home when the battery runs low."""
        robot.drain()
        if robot.battery < 20:
            robot.go_home()
            return Expect("returning")
        return Stay()


class Returning(State):
    """Heading home with the brushes stopped."""

    name = "returning"
    label = "Returning"
    checks = ("off dock", "brushes stopped", "heading home", "no error")
    transitions = {"charging": "dock contacts closed", "stuck": "error flag"}

    def detect(self, robot: FakeRobot) -> Evidence:
        """Match the returning evidence read from the hardware."""
        return {
            "off dock": not robot.on_dock,
            "brushes stopped": not robot.brushes,
            "heading home": robot.heading_home,
            "no error": not robot.error,
        }

    def act(self, robot: FakeRobot, ctx: dict[str, Any]) -> Stay:
        """Dock and wait for the contacts to confirm charging."""
        robot.dock()
        return Stay()


class Charging(State):
    """On the dock and charging: the cycle is complete."""

    name = "charging"
    label = "Charging"
    checks = ("on dock", "charging", "no error")
    final = True

    def detect(self, robot: FakeRobot) -> Evidence:
        """Match the charging evidence read from the hardware."""
        return {
            "on dock": robot.on_dock,
            "charging": robot.charging,
            "no error": not robot.error,
        }


class Stuck(State):
    """The error flag is set: a human has to look at the robot."""

    name = "stuck"
    label = "Stuck"
    checks = ("error flag set",)
    handoff = True
    need = "human to clear the error flag"

    def detect(self, robot: FakeRobot) -> Evidence:
        """Match while the error flag is set."""
        return {"error flag set": robot.error}

    def act(self, robot: FakeRobot, ctx: dict[str, Any]) -> Stay:
        """Wait in place for the human."""
        return Stay()


class FakeRobot:
    """Stand-in for robot hardware, with the surface the states read."""

    def __init__(self) -> None:
        """Start docked and full, no error."""
        self.on_dock = True
        self.charging = False
        self.brushes = False
        self.heading_home = False
        self.error = False
        self.battery = 100
        self.commands: list[str] = []

    def start_cleaning(self) -> None:
        """Leave the dock and spin the brushes."""
        self.commands.append("start")
        self.on_dock = False
        self.brushes = True

    def drain(self) -> None:
        """Burn battery while cleaning."""
        self.battery -= 30

    def go_home(self) -> None:
        """Stop the brushes and head for the dock."""
        self.commands.append("go_home")
        self.brushes = False
        self.heading_home = True

    def dock(self) -> None:
        """Close the dock contacts and start charging."""
        self.commands.append("dock")
        self.on_dock = True
        self.heading_home = False
        self.charging = True


if __name__ == "__main__":
    main()
