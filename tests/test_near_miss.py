"""Near misses: the anomaly names states that almost matched."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from expect_observe import (
    Anomaly,
    AsyncMachine,
    AsyncState,
    Expect,
    Machine,
    NearMiss,
    State,
)


class LoginForm(State):
    name = "login_form"
    transitions = {"inbox": "submitted"}

    def detect(self, world: dict[str, bool]) -> dict[str, bool]:
        return {
            "email_visible": world["email"],
            "password_visible": world["password"],
            "submit_visible": world["submit"],
        }

    def act(self, world: dict[str, bool], ctx: Any) -> Expect:
        return Expect("inbox")


class Inbox(State):
    name = "inbox"
    final = True

    def detect(self, world: dict[str, bool]) -> dict[str, bool]:
        return {"list_visible": world["inbox"]}


class Banner(State):
    name = "banner"

    def detect(self, world: dict[str, bool]) -> bool:
        return world["banner"]


def world(**overrides: bool) -> dict[str, bool]:
    base = {
        "email": True,
        "password": True,
        "submit": False,
        "inbox": False,
        "banner": False,
    }
    base.update(overrides)
    return base


def run_unknown(**machine_kwargs: Any) -> Anomaly:
    machine = Machine(
        "mail",
        states=[LoginForm(), Banner(), Inbox()],
        unknown_grace_cycles=0,
        **machine_kwargs,
        poll=0,
    )
    with pytest.raises(Anomaly) as raised:
        machine.run(world(), ctx={})
    return raised.value


def test_one_missing_check_is_named() -> None:
    anomaly = run_unknown()
    assert anomaly.kind == "unknown"
    assert anomaly.near_misses == (
        NearMiss(state="login_form", missing=("submit_visible",)),
    )


def test_two_missing_need_the_sensitivity_raised() -> None:
    machine = Machine(
        "mail",
        states=[LoginForm(), Inbox()],
        unknown_grace_cycles=0,
        poll=0,
    )
    with pytest.raises(Anomaly) as raised:
        machine.run(world(password=False), ctx={})
    assert raised.value.near_misses == ()

    machine = Machine(
        "mail",
        states=[LoginForm(), Inbox()],
        unknown_grace_cycles=0,
        near_miss_max_missing=2,
        poll=0,
    )
    with pytest.raises(Anomaly) as raised:
        machine.run(world(password=False), ctx={})
    assert raised.value.near_misses == (
        NearMiss(
            state="login_form",
            missing=("password_visible", "submit_visible"),
        ),
    )


def test_nothing_held_is_not_near() -> None:
    machine = Machine(
        "mail",
        states=[LoginForm(), Inbox()],
        unknown_grace_cycles=0,
        near_miss_max_missing=3,
        poll=0,
    )
    with pytest.raises(Anomaly) as raised:
        machine.run(
            world(email=False, password=False, submit=False),
            ctx={},
        )
    assert raised.value.near_misses == ()


def test_plain_boolean_detector_is_never_near() -> None:
    # Banner returned False, normalized to one failed check with
    # nothing held; Inbox held nothing either. Only the form,
    # with checks held, is named.
    anomaly = run_unknown(near_miss_max_missing=5)
    assert [near.state for near in anomaly.near_misses] == ["login_form"]


def test_zero_turns_near_misses_off() -> None:
    assert run_unknown(near_miss_max_missing=0).near_misses == ()


@pytest.mark.parametrize("value", [-1, True, 1.5, "1", None])
def test_invalid_sensitivity_is_refused(value: Any) -> None:
    with pytest.raises(ValueError, match="near_miss_max_missing"):
        Machine(
            "mail",
            states=[LoginForm(), Inbox()],
            near_miss_max_missing=value,
            poll=0,
        )


def test_ambiguous_anomaly_carries_near_misses() -> None:
    class Twin(State):
        name = "twin"
        transitions = {"inbox": "submitted"}

        def detect(self, world: dict[str, bool]) -> dict[str, bool]:
            return {"email_visible": world["email"]}

    class Almost(State):
        name = "almost"

        def detect(self, world: dict[str, bool]) -> dict[str, bool]:
            return {
                "email_visible": world["email"],
                "list_visible": world["inbox"],
            }

    machine = Machine(
        "mail",
        states=[LoginForm(), Twin(), Almost(), Inbox()],
        unknown_grace_cycles=0,
        poll=0,
    )
    with pytest.raises(Anomaly) as raised:
        machine.run(world(submit=True, inbox=False), ctx={})
    # LoginForm and Twin both match and nothing breaks the tie;
    # Almost failed by one check and is named alongside.
    assert raised.value.kind == "ambiguous"
    assert raised.value.near_misses == (
        NearMiss(state="almost", missing=("list_visible",)),
    )


def test_fewest_missing_reads_first() -> None:
    class Farther(State):
        name = "farther"

        def detect(self, world: dict[str, bool]) -> dict[str, bool]:
            return {
                "email_visible": world["email"],
                "password_visible": world["password"],
                "list_visible": world["inbox"],
            }

    machine = Machine(
        "mail",
        states=[Farther(), LoginForm(), Inbox()],
        near_miss_max_missing=2,
        poll=0,
    )
    with pytest.raises(Anomaly) as raised:
        machine.observe(world(password=False, submit=True))
    assert [near.state for near in raised.value.near_misses] == [
        "login_form",
        "farther",
    ]


def test_other_anomalies_carry_no_near_misses() -> None:
    machine = Machine(
        "mail",
        states=[LoginForm(), Inbox()],
        max_acts_per_state=1,
        poll=0,
    )
    with pytest.raises(Anomaly) as raised:
        machine.run(world(submit=True), ctx={})
    assert raised.value.kind == "act_budget"
    assert raised.value.near_misses == ()


class AsyncLoginForm(AsyncState):
    name = "login_form"
    transitions = {"inbox": "submitted"}

    async def detect(self, world: dict[str, bool]) -> dict[str, bool]:
        return {
            "email_visible": world["email"],
            "submit_visible": world["submit"],
        }


class AsyncInbox(AsyncState):
    name = "inbox"
    final = True

    async def detect(self, world: dict[str, bool]) -> dict[str, bool]:
        return {"list_visible": world["inbox"]}


def test_async_unknown_names_the_near_miss() -> None:
    machine = AsyncMachine(
        "mail",
        states=[AsyncLoginForm(), AsyncInbox()],
        unknown_grace_cycles=0,
        poll=0,
    )
    with pytest.raises(Anomaly) as raised:
        asyncio.run(machine.run(world(), ctx={}))
    assert raised.value.kind == "unknown"
    assert raised.value.near_misses == (
        NearMiss(state="login_form", missing=("submit_visible",)),
    )
