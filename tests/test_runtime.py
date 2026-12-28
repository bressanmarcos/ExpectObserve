"""get_runtime(): the frozen cycle snapshot a state can read."""

import asyncio
import dataclasses

import pytest

from expect_observe import (
    Anomaly,
    AsyncMachine,
    AsyncState,
    Expect,
    Machine,
    NoActiveRun,
    Runtime,
    State,
    Stay,
    get_runtime,
)


def test_act_reads_previous_and_returns_there() -> None:
    """A popup closes and expects the state it interrupted."""
    seen: list[Runtime] = []

    class Login(State):
        name = "login"
        transitions = {"inbox": "signed in", "banner": "banner opened"}

        def detect(self, world):
            return world["screen"] == "login" and not world["banner"]

        def act(self, world, ctx):
            if not world["banner_shown"]:
                world["banner"] = True
                world["banner_shown"] = True
                return Expect("inbox")
            world["screen"] = "inbox"
            return Expect("inbox")

    class Banner(State):
        name = "banner"
        transitions = {"login": "close"}

        def detect(self, world):
            return world["banner"]

        def act(self, world, ctx):
            runtime = get_runtime()
            seen.append(runtime)
            assert runtime.previous is not None
            world["banner"] = False
            return Expect(runtime.previous)

    class Inbox(State):
        name = "inbox"
        final = True

        def detect(self, world):
            return world["screen"] == "inbox"

    world = {"screen": "login", "banner": False, "banner_shown": False}
    machine = Machine("popup", states=[Login(), Banner(), Inbox()], poll=0)
    assert machine.run(world, ctx={}).state == "inbox"
    assert len(seen) == 1
    runtime = seen[0]
    assert runtime.state == "banner"
    assert runtime.previous == "login"
    assert runtime.expected == ("inbox",)
    assert runtime.cycle == 2
    assert runtime.acts_in_state == 1
    assert runtime.seconds_in_state >= 0


def test_detect_reads_runtime() -> None:
    """A detector sees the expectation it is being tested against."""
    seen: list[Runtime] = []

    class Start(State):
        name = "start"
        transitions = {"done": ""}

        def detect(self, world):
            return world["screen"] == "start"

        def act(self, world, ctx):
            world["screen"] = "done"
            return Expect("done")

    class DoneState(State):
        name = "done"
        final = True

        def detect(self, world):
            seen.append(get_runtime())
            return world["screen"] == "done"

    machine = Machine("detect", states=[Start(), DoneState()], poll=0)
    assert machine.run({"screen": "start"}, ctx={}).state == "done"
    first, second = seen[0], seen[-1]
    assert (first.state, first.previous, first.expected, first.cycle) == (
        "done",
        None,
        (),
        1,
    )
    assert (second.state, second.previous, second.expected, second.cycle) == (
        "done",
        "start",
        ("done",),
        2,
    )
    assert second.acts_in_state == 0
    assert second.seconds_in_state == 0


def test_acts_and_cycle_advance_while_staying() -> None:
    seen: list[Runtime] = []

    class Waiting(State):
        name = "waiting"
        transitions = {"done": ""}

        def detect(self, world):
            return not world["ready"]

        def act(self, world, ctx):
            seen.append(get_runtime())
            if len(seen) == 2:
                world["ready"] = True
                return Expect("done")
            return Stay()

    class DoneState(State):
        name = "done"
        final = True

        def detect(self, world):
            return world["ready"]

    machine = Machine("waiting", states=[Waiting(), DoneState()], poll=0)
    machine.run({"ready": False}, ctx={})
    assert [r.acts_in_state for r in seen] == [1, 2]
    assert [r.cycle for r in seen] == [1, 2]
    assert seen[0].expected == ()
    assert seen[1].expected == ("waiting",)
    assert seen[1].previous is None


def test_runtime_is_frozen() -> None:
    runtime = Runtime(
        state="a",
        previous=None,
        expected=(),
        cycle=1,
        acts_in_state=0,
        seconds_in_state=0.0,
    )
    field = "state"
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(runtime, field, "b")


def test_outside_a_run_it_raises_named_error() -> None:
    with pytest.raises(NoActiveRun):
        get_runtime()


def test_reset_after_act_exception() -> None:
    class Boom(State):
        name = "boom"
        transitions = {"done": ""}

        def detect(self, world):
            return True

        def act(self, world, ctx):
            assert get_runtime().state == "boom"
            raise RuntimeError("boom")

    class DoneState(State):
        name = "done"
        final = True

        def detect(self, world):
            return False

    machine = Machine("boom", states=[Boom(), DoneState()], poll=0)
    with pytest.raises(RuntimeError, match="boom"):
        machine.run({}, ctx={})
    with pytest.raises(NoActiveRun):
        get_runtime()


def test_reset_after_anomaly() -> None:
    class Start(State):
        name = "start"
        transitions = {"done": ""}

        def detect(self, world):
            return world == "start"

        def act(self, world, ctx):
            assert get_runtime().state == "start"
            return Expect("done")

    class DoneState(State):
        name = "done"
        final = True

        def detect(self, world):
            return False

    # Strict: expecting an undeclared destination is an anomaly
    # raised after act() returns, outside the runtime scope.
    class Rogue(Start):
        name = "start"

        def act(self, world, ctx):
            assert get_runtime().state == "start"
            return Expect("elsewhere")

    class Elsewhere(State):
        name = "elsewhere"

        def detect(self, world):
            return False

    machine = Machine(
        "rogue",
        states=[Rogue(), DoneState(), Elsewhere()],
        mode="strict",
        poll=0,
    )
    with pytest.raises(Anomaly) as excinfo:
        machine.run("start", ctx={})
    assert excinfo.value.kind == "undeclared"
    with pytest.raises(NoActiveRun):
        get_runtime()


def test_reset_after_unknown_anomaly() -> None:
    class Never(State):
        name = "never"
        transitions = {"done": ""}

        def detect(self, world):
            assert get_runtime().state == "never"
            return False

        def act(self, world, ctx):  # pragma: no cover - never observed
            return None

    class DoneState(State):
        name = "done"
        final = True

        def detect(self, world):
            return False

    machine = Machine(
        "never", states=[Never(), DoneState()], unknown_grace_cycles=0, poll=0
    )
    with pytest.raises(Anomaly) as excinfo:
        machine.run({}, ctx={})
    assert excinfo.value.kind == "unknown"
    with pytest.raises(NoActiveRun):
        get_runtime()


def test_async_concurrent_machines_are_isolated() -> None:
    seen: dict[str, list[Runtime]] = {"one": [], "two": []}

    def build(tag: str) -> AsyncMachine:
        class Start(AsyncState):
            name = f"start_{tag}"
            transitions = {f"done_{tag}": ""}

            async def detect(self, world):
                await asyncio.sleep(0.01)
                seen[tag].append(get_runtime())
                return world["screen"] == "start"

            async def act(self, world, ctx):
                await asyncio.sleep(0.01)
                seen[tag].append(get_runtime())
                world["screen"] = "done"
                return Expect(f"done_{tag}")

        class DoneState(AsyncState):
            name = f"done_{tag}"
            final = True

            async def detect(self, world):
                await asyncio.sleep(0.01)
                seen[tag].append(get_runtime())
                return world["screen"] == "done"

        return AsyncMachine(tag, states=[Start(), DoneState()], poll=0)

    async def main() -> None:
        results = await asyncio.gather(
            build("one").run({"screen": "start"}, ctx={}),
            build("two").run({"screen": "start"}, ctx={}),
        )
        assert [r.state for r in results] == ["done_one", "done_two"]

    asyncio.run(main())
    for tag in ("one", "two"):
        assert seen[tag], tag
        for runtime in seen[tag]:
            assert runtime.state.endswith(f"_{tag}")
            if runtime.previous is not None:
                assert runtime.previous.endswith(f"_{tag}")
    with pytest.raises(NoActiveRun):
        get_runtime()
