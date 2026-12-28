"""Transient unknown grace: warn once, ride through, then anomaly."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

from expect_observe import (
    Anomaly,
    AsyncMachine,
    AsyncState,
    Expect,
    Finished,
    Machine,
    Paused,
    State,
    UnknownState,
)


class Login(State):
    name = "login"
    transitions = {"hub": "submit"}

    def detect(self, world: list[str]) -> bool:
        return world[0] == "login"

    def act(self, world: list[str], ctx: Any) -> Expect:
        return Expect("hub")


class Hub(State):
    name = "hub"
    final = True

    def detect(self, world: list[str]) -> dict[str, bool]:
        return {"hub shown": world[0] == "hub"}


def sequence_sleep(world: list[str], values: list[str]):
    remaining = list(values)

    def sleep(_seconds: float) -> None:
        if remaining:
            world[0] = remaining.pop(0)

    return sleep


def test_within_grace_warns_once_and_resumes(caplog) -> None:
    world = ["login"]
    machine = Machine(
        "demo",
        states=[Login(), Hub()],
        poll=0,
        sleep=sequence_sleep(world, ["loading", "loading", "hub"]),
    )
    with caplog.at_level(logging.WARNING, logger="expect_observe"):
        result = machine.run(
            world,
            None,
        )
    assert isinstance(result, Finished)
    assert result.state == "hub"
    assert len(result.unknown_episodes) == 1
    episode = result.unknown_episodes[0]
    assert episode.previous == "login"
    assert episode.expected == ("hub",)
    assert episode.cycles == 2
    assert episode.grace_cycles == 3
    assert episode.evidence == {
        "login": {"login": False},
        "hub": {"hub shown": False},
    }
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "No state matched" in message
    assert "transient moment" in message
    assert "Model the transient state" in message
    assert "raise unknown_grace_cycles" in message
    assert message.rstrip().endswith(
        "Evidence: {'login': {'login': False}, 'hub': {'hub shown': False}}"
    )


def test_callback_once_per_episode_and_candidate_resets() -> None:
    world = ["login"]
    seen: list[UnknownState] = []
    machine = Machine(
        "demo",
        states=[Login(), Hub()],
        poll=0,
        sleep=sequence_sleep(world, ["loading", "login", "loading", "loading", "hub"]),
    )
    machine.on_unknown(seen.append)
    result = machine.run(
        world,
        None,
    )
    assert [u.cycles for u in seen] == [1, 1]
    assert isinstance(result, Finished)
    assert [e.cycles for e in result.unknown_episodes] == [1, 2]


def test_beyond_grace_raises_unknown_with_evidence() -> None:
    world = ["login"]
    seen: list[UnknownState] = []
    machine = Machine(
        "demo",
        states=[Login(), Hub()],
        unknown_grace_cycles=2,
        poll=0,
        sleep=sequence_sleep(world, ["loading"] * 5),
    )
    with pytest.raises(Anomaly) as excinfo:
        machine.on_unknown(seen.append)
        machine.run(
            world,
            None,
        )
    assert excinfo.value.kind == "unknown"
    assert "unknown cycle 3 of 2 grace cycles" in excinfo.value.detail
    assert "Evidence:" in excinfo.value.detail
    assert len(seen) == 1


def test_zero_grace_raises_on_first_unknown() -> None:
    world = ["nowhere"]
    machine = Machine(
        "demo",
        states=[Login(), Hub()],
        unknown_grace_cycles=0,
        poll=0,
        sleep=lambda _: None,
    )
    with pytest.raises(Anomaly) as excinfo:
        machine.run(world, None)
    assert excinfo.value.kind == "unknown"
    assert "unknown cycle 1 of 0 grace cycles" in excinfo.value.detail


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize(
    ("grace", "max_cycles", "anomaly_kind"),
    [(2, 10, "unknown"), (5, 2, "max_cycles")],
)
def test_empty_machine_does_not_stop_on_unknown(
    kind, grace, max_cycles, anomaly_kind
) -> None:
    stop_calls = []

    def should_stop() -> bool:
        stop_calls.append(True)
        return True

    settings: dict[str, Any] = {
        "states": [],
        "poll": 0,
        "unknown_grace_cycles": grace,
        "max_cycles": max_cycles,
        "should_stop": should_stop,
    }
    with pytest.raises(Anomaly) as excinfo:
        if kind == "sync":
            Machine("empty", **settings).run(None, None)
        else:
            asyncio.run(AsyncMachine("empty", **settings).run(None, None))
    assert excinfo.value.kind == anomaly_kind
    assert stop_calls == []


def test_negative_grace_refused() -> None:
    with pytest.raises(ValueError, match="unknown_grace_cycles"):
        Machine("demo", states=[Login(), Hub()], unknown_grace_cycles=-1, poll=0)


def test_paused_carries_episode_summary() -> None:
    class Gate(State):
        name = "gate"
        handoff = True
        transitions = {"hub": ""}

        def detect(self, world: list[str]) -> bool:
            return world[0] == "gate"

    world = ["login"]
    login = Login()
    login.transitions = {"gate": "submit"}
    machine = Machine(
        "demo",
        states=[login, Gate(), Hub()],
        poll=0,
        sleep=sequence_sleep(world, ["loading", "gate"]),
    )
    machine.on_unknown(lambda unknown: None)
    result = machine.run(
        world,
        None,
    )
    assert isinstance(result, Paused)
    assert [e.cycles for e in result.unknown_episodes] == [1]


def test_episode_in_store_draws_dashed_unknown_node(tmp_path) -> None:
    store = tmp_path / "observed.json"
    world = ["login"]
    machine = Machine(
        "demo",
        states=[Login(), Hub()],
        store=store,
        poll=0,
        sleep=sequence_sleep(world, ["loading", "hub"]),
    )
    machine.on_unknown(lambda unknown: None)
    machine.run(
        world,
        None,
    )
    assert "unknown_observed" in machine.to_mermaid()
    assert "-.->" in machine.to_mermaid()
    assert 'label="unknown (observed)"' in machine.to_dot()
    assert "Unknown (observed)" in machine.to_svg()
    assert "stroke-dasharray" in machine.to_svg()
    recreated = Machine("demo", states=[Login(), Hub()], store=store, poll=0)
    assert "unknown_observed" in recreated.to_mermaid()


class AsyncLogin(AsyncState):
    name = "login"
    transitions = {"hub": "submit"}

    async def detect(self, world: list[str]) -> bool:
        return world[0] == "login"

    async def act(self, world: list[str], ctx: Any) -> Expect:
        return Expect("hub")


class AsyncHub(AsyncState):
    name = "hub"
    final = True

    async def detect(self, world: list[str]) -> dict[str, bool]:
        return {"hub shown": world[0] == "hub"}


def async_sequence_sleep(world: list[str], values: list[str]):
    remaining = list(values)

    async def sleep(_seconds: float) -> None:
        if remaining:
            world[0] = remaining.pop(0)

    return sleep


def test_async_within_grace_callback_once_and_summary() -> None:
    world = ["login"]
    seen: list[UnknownState] = []

    async def on_unknown(unknown: UnknownState) -> None:
        seen.append(unknown)

    machine = AsyncMachine(
        "demo",
        states=[AsyncLogin(), AsyncHub()],
        poll=0,
        sleep=async_sequence_sleep(world, ["loading", "loading", "hub"]),
    )
    machine.on_unknown(on_unknown)
    result = asyncio.run(
        machine.run(
            world,
            None,
        )
    )
    assert isinstance(result, Finished)
    assert result.state == "hub"
    assert len(seen) == 1
    assert seen[0].cycles == 1
    assert [e.cycles for e in result.unknown_episodes] == [2]


def test_async_beyond_grace_and_zero_raise() -> None:
    world = ["login"]
    machine = AsyncMachine(
        "demo",
        states=[AsyncLogin(), AsyncHub()],
        unknown_grace_cycles=1,
        poll=0,
        sleep=async_sequence_sleep(world, ["loading"] * 4),
    )
    with pytest.raises(Anomaly) as excinfo:
        machine.on_unknown(lambda unknown: asyncio.sleep(0))
        asyncio.run(
            machine.run(
                world,
                None,
            )
        )
    assert excinfo.value.kind == "unknown"

    zero = AsyncMachine(
        "demo",
        states=[AsyncLogin(), AsyncHub()],
        unknown_grace_cycles=0,
        poll=0,
        sleep=lambda _: asyncio.sleep(0),
    )
    with pytest.raises(Anomaly) as excinfo:
        asyncio.run(zero.run(["nowhere"], None))
    assert excinfo.value.kind == "unknown"
    assert "unknown cycle 1 of 0 grace cycles" in excinfo.value.detail
