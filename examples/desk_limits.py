"""Dispatch desk with overlapping evidence, unknown gaps, and ties.

The happy path is a short packing line. Around it the world keeps
signals that also match: the shift is open, the catalog is up, a
QA hold and a blocked banner can cover the same station. Priority
breaks some of those ties. History and expectation break others.
Two stretches match nothing: the desk rides the first through
grace, then a later run stays blank past grace. A last run lets
two equal states match at once and stops on ``ambiguous``.

The dashboard sees three executions: the finished desk, the
unknown stop, and the ambiguous stop.
"""

from __future__ import annotations

from typing import Any

from expect_observe import (
    Anomaly,
    Done,
    Evidence,
    Expect,
    Machine,
    Paused,
    State,
)


def main() -> None:
    """Run the desk, then the unknown stop and the ambiguous stop."""
    from expect_observe_dashboard import DashboardReporter

    desk = Desk()
    machine = build_desk()
    reporter = DashboardReporter(machine.snapshot())
    machine.on_observe(reporter.on_observe, wait=True)
    machine.on_cycle(reporter.on_cycle, wait=True)
    machine.on_unknown(lambda episode: None, wait=True)
    result = machine.run(
        desk,
        ctx={"review": None},
        poll=0,
        sleep=desk.sleep,
    )
    if isinstance(result, Paused):
        resolve_review(desk, result)
        result = machine.resume(desk, ctx={"review": None}, poll=0, sleep=desk.sleep)
    reporter.close()
    print(result.state)

    blank = Desk()
    blank.screen = "blank"
    unknown_machine = build_unknown_stop()
    unknown_reporter = DashboardReporter(unknown_machine.snapshot())
    unknown_machine.on_observe(unknown_reporter.on_observe, wait=True)
    unknown_machine.on_cycle(unknown_reporter.on_cycle, wait=True)
    unknown_machine.on_unknown(lambda episode: None, wait=True)
    try:
        unknown_machine.run(
            blank,
            ctx={},
            poll=0,
        )
    except Anomaly as anomaly:
        print(anomaly.kind)
    unknown_reporter.close()

    tie = {"both": True}
    tie_machine = build_ambiguous_stop()
    tie_reporter = DashboardReporter(tie_machine.snapshot())
    tie_machine.on_observe(tie_reporter.on_observe, wait=True)
    tie_machine.on_cycle(tie_reporter.on_cycle, wait=True)
    try:
        tie_machine.run(
            tie,
            ctx={},
            poll=0,
        )
    except Anomaly as anomaly:
        print(anomaly.kind)
    tie_reporter.close()


def build_desk() -> Machine:
    """Build the packing desk: overlaps, grace, priority, handoff."""
    return Machine(
        "desk",
        states=[
            ShiftOpen(),
            CatalogOpen(),
            Idle(),
            Queued(),
            Picking(),
            Packed(),
            QaHold(),
            Labeled(),
            Blocked(),
            Review(),
            Shipping(),
            Shipped(),
        ],
        unknown_grace_cycles=3,
        near_miss_max_missing=2,
    )


def build_unknown_stop() -> Machine:
    """Build a desk that stays blank past the unknown grace."""
    return Machine(
        "desk_unknown",
        states=[Waiting()],
        perpetual=True,
        unknown_grace_cycles=1,
        near_miss_max_missing=2,
    )


def build_ambiguous_stop() -> Machine:
    """Build two equal states that can match the same mark."""
    return Machine(
        "desk_ambiguous",
        states=[LeftMark(), RightMark()],
        perpetual=True,
    )


def resolve_review(desk: Desk, paused: Paused) -> bool:
    """Accept the review and mark the tote shipped."""
    print("paused:", paused.state, "needs", paused.need)
    desk.review = False
    desk.shipping = False
    desk.shipped = True
    desk.screen = "shipped"
    return True


class ShiftOpen(State):
    """The shift clock is running under every other screen."""

    name = "shift_open"
    label = "Shift open"
    priority = -8
    checks = ("shift clock running", "desk powered")

    def detect(self, desk: Desk) -> Evidence:
        """Match while the shift is open and the screen is modeled."""
        return {
            "shift clock running": desk.shift and desk.screen != "blank",
            "desk powered": desk.powered,
        }


class CatalogOpen(State):
    """The catalog pane stays up beside the active job."""

    name = "catalog_open"
    label = "Catalog open beside the job"
    priority = -4
    checks = ("catalog pane visible", "no catalog fault")

    def detect(self, desk: Desk) -> Evidence:
        """Match the catalog, or raise once when the feed drops."""
        if desk.catalog_fault:
            desk.catalog_fault = False
            raise RuntimeError("catalog feed dropped")
        return {
            "catalog pane visible": desk.catalog and desk.screen != "blank",
            "no catalog fault": not desk.catalog_fault,
        }


class Idle(State):
    """No tote on the station."""

    name = "idle"
    label = "Idle"
    checks = ("no job on the desk", "station free", "not blocked")
    transitions = {
        "queued": "job accepted onto the desk",
        "*": "desk accepts any observed branch",
    }

    def detect(self, desk: Desk) -> Evidence:
        """Match the empty desk."""
        return {
            "no job on the desk": not desk.job,
            "station free": not desk.station,
            "not blocked": not desk.blocked,
        }

    def act(self, desk: Desk, ctx: dict[str, Any]) -> Expect:
        """Take the waiting job and expect the queue."""
        desk.job = True
        desk.screen = "queued"
        return Expect("queued")


class Queued(State):
    """A job is accepted and not yet on the station."""

    name = "queued"
    label = "Queued"
    checks = ("job on the desk", "station still free", "screen queued")
    transitions = {"picking": "tote placed and station occupied"}

    def detect(self, desk: Desk) -> Evidence:
        """Match the queued job."""
        return {
            "job on the desk": desk.job,
            "station still free": not desk.station,
            "screen queued": desk.screen == "queued",
        }

    def act(self, desk: Desk, ctx: dict[str, Any]) -> Expect:
        """Place the tote and expect picking."""
        desk.station = True
        desk.screen = "picking"
        return Expect("picking")


class Picking(State):
    """The tote is open and items are leaving the shelf."""

    name = "picking"
    label = "Picking the tote"
    checks = (
        "station occupied",
        "job on the desk",
        "tote not packed yet",
        "screen picking",
    )
    transitions = {"packed": "picker confirmed the tote left the station"}

    def detect(self, desk: Desk) -> Evidence:
        """Match picking while the tote is still open."""
        return {
            "station occupied": desk.station,
            "job on the desk": desk.job,
            "tote not packed yet": not desk.packed,
            "screen picking": desk.screen == "picking",
        }

    def act(self, desk: Desk, ctx: dict[str, Any]) -> Expect:
        """Pack the tote, then leave the desk blank for two cycles."""
        desk.packed = True
        desk.screen = "blank"
        desk.blank_sleeps = 0
        desk.catalog_fault = True
        return Expect("packed")


class Packed(State):
    """The tote is closed. The label may already be printed."""

    name = "packed"
    label = "Packed, waiting for the carrier label"
    checks = (
        "tote packed",
        "station occupied",
        "job on the desk",
        "screen packed or labeled",
    )
    transitions = {
        "labeled": "carrier label printed",
        "qa_hold": "qa stopped the tote",
    }

    def detect(self, desk: Desk) -> Evidence:
        """Match a packed tote, including after the label exists."""
        return {
            "tote packed": desk.packed,
            "station occupied": desk.station,
            "job on the desk": desk.job,
            "screen packed or labeled": desk.screen in {"packed", "labeled"},
        }

    def act(self, desk: Desk, ctx: dict[str, Any]) -> Expect:
        """Send the tote to QA once, expecting the label."""
        desk.qa = True
        return Expect("labeled")


class QaHold(State):
    """QA stopped the tote. Higher priority than the packing line."""

    name = "qa_hold"
    label = "QA hold"
    priority = 8
    checks = ("qa flag set", "tote packed")
    transitions = {"labeled": "qa released the tote"}

    def detect(self, desk: Desk) -> Evidence:
        """Match while QA holds the packed tote."""
        return {"qa flag set": desk.qa, "tote packed": desk.packed}

    def act(self, desk: Desk, ctx: dict[str, Any]) -> Expect:
        """Release QA, print the label, and expect labeled."""
        desk.qa = False
        desk.labeled = True
        desk.screen = "labeled"
        return Expect("labeled")


class Labeled(State):
    """The carrier label is on the packed tote."""

    name = "labeled"
    label = "Labeled"
    checks = ("label printed", "tote packed", "station occupied", "not shipping yet")
    transitions = {"shipping": "tote released to the dock"}

    def detect(self, desk: Desk) -> Evidence:
        """Match the labeled tote."""
        return {
            "label printed": desk.labeled,
            "tote packed": desk.packed,
            "station occupied": desk.station,
            "not shipping yet": not desk.shipping,
        }

    def act(self, desk: Desk, ctx: dict[str, Any]) -> Expect:
        """Raise the blocked banner and expect shipping."""
        desk.blocked = True
        return Expect("shipping")


class Blocked(State):
    """A blocked banner covers the desk."""

    name = "blocked"
    label = "Blocked banner over the desk"
    priority = 20
    checks = ("blocked banner visible",)
    transitions = {"labeled": "banner cleared"}

    def detect(self, desk: Desk) -> Evidence:
        """Match while the banner is up."""
        return {"blocked banner visible": desk.blocked}

    def act(self, desk: Desk, ctx: dict[str, Any]) -> None:
        """Clear the banner and expect nothing."""
        desk.blocked = False
        desk.screen = "shipping"
        desk.shipping = True
        return None


class Review(State):
    """A person has to confirm the tote before it ships."""

    name = "review"
    label = "Manual review"
    priority = 12
    checks = ("review requested",)
    handoff = True
    need = "confirm the tote before shipping"
    transitions = {"shipped": "review accepted"}

    def detect(self, desk: Desk) -> Evidence:
        """Match while review is requested."""
        return {"review requested": desk.review}

    def act(self, desk: Desk, ctx: dict[str, Any]) -> Done | Expect:
        """Hand off until the caller records a decision."""
        if ctx.get("review") != "accept":
            return Done()
        desk.shipped = True
        desk.screen = "shipped"
        return Expect("shipped")


class Shipping(State):
    """The tote left the station and is moving to the dock."""

    name = "shipping"
    label = "Shipping"
    checks = ("tote shipping", "not shipped yet")
    transitions = {"review": "review requested at the dock"}

    def detect(self, desk: Desk) -> Evidence:
        """Match shipping."""
        return {
            "tote shipping": desk.shipping,
            "not shipped yet": not desk.shipped,
        }

    def act(self, desk: Desk, ctx: dict[str, Any]) -> Expect:
        """Ask for review and expect shipped."""
        desk.review = True
        return Expect("shipped")


class Shipped(State):
    """The tote is shipped. The job is done."""

    name = "shipped"
    label = "Shipped"
    checks = ("tote shipped", "review closed")
    final = True

    def detect(self, desk: Desk) -> Evidence:
        """Match the shipped tote."""
        return {
            "tote shipped": desk.shipped,
            "review closed": not desk.review,
        }


class Waiting(State):
    """A modeled wait that the blank desk never confirms."""

    name = "waiting"
    label = "Waiting for a modeled screen"
    checks = ("wait screen visible", "desk powered")

    def detect(self, desk: Desk) -> Evidence:
        """Almost match the blank desk: power holds, the screen does not."""
        return {
            "wait screen visible": desk.screen == "waiting",
            "desk powered": desk.powered,
        }


class LeftMark(State):
    """One of two equal marks on the same signal."""

    name = "left"
    label = "Left mark"
    checks = ("shared mark visible",)

    def detect(self, world: dict[str, bool]) -> Evidence:
        """Match the shared mark."""
        return {"shared mark visible": world["both"]}


class RightMark(State):
    """The other equal mark on the same signal."""

    name = "right"
    label = "Right mark"
    checks = ("shared mark visible",)

    def detect(self, world: dict[str, bool]) -> Evidence:
        """Match the same shared mark."""
        return {"shared mark visible": world["both"]}


class Desk:
    """Stand-in for the packing desk the states read."""

    def __init__(self) -> None:
        """Start idle, with the shift and catalog already up."""
        self.screen = "idle"
        self.powered = True
        self.shift = True
        self.catalog = True
        self.catalog_fault = False
        self.job = False
        self.station = False
        self.packed = False
        self.labeled = False
        self.qa = False
        self.blocked = False
        self.review = False
        self.shipping = False
        self.shipped = False
        self.blank_sleeps = 0

    def sleep(self, seconds: float) -> None:
        """Advance the blank gap after a cycle, with no real wait."""
        if self.screen != "blank":
            return
        self.blank_sleeps += 1
        if self.blank_sleeps >= 3:
            self.screen = "packed"


if __name__ == "__main__":
    main()
