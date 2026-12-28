"""machine.snapshot(): declared shape as frozen serializable data."""

import json
from dataclasses import FrozenInstanceError, asdict
from typing import Any, cast

import pytest

from expect_observe import (
    AsyncMachine,
    AsyncState,
    Machine,
    MachineSnapshot,
    State,
    StateSnapshot,
    TransitionSnapshot,
)


class Form(State):
    name = "form"
    label = "Signup form"
    checks = ("email field", "submit shown")
    transitions = {"sent": "submit", "*": "close"}
    priority = -1

    def detect(self, world):
        return True


class Review(State):
    name = "review"
    handoff = True
    transitions = {"sent": "approved"}

    def detect(self, world):
        return False


class Sent(State):
    name = "sent"
    final = True

    def detect(self, world):
        return False


def make_machine() -> Machine:
    return Machine(
        "signup",
        states=[Form(), Review(), Sent()],
        mode="strict",
        near_miss_max_missing=2,
        poll=0,
    )


def test_snapshot_carries_declared_shape_and_config() -> None:
    snapshot = make_machine().snapshot()
    assert snapshot == MachineSnapshot(
        machine="signup",
        mode="strict",
        perpetual=False,
        near_miss_max_missing=2,
        states=(
            StateSnapshot(
                name="form",
                label="Signup form",
                checks=("email field", "submit shown"),
                priority=-1,
                final=False,
                handoff=False,
            ),
            StateSnapshot(
                name="review",
                label="review",
                checks=(),
                priority=0,
                final=False,
                handoff=True,
            ),
            StateSnapshot(
                name="sent",
                label="sent",
                checks=(),
                priority=0,
                final=True,
                handoff=False,
            ),
        ),
        transitions=(
            TransitionSnapshot(source="form", target="sent", label="submit"),
            TransitionSnapshot(source="form", target="*", label="close"),
            TransitionSnapshot(source="review", target="sent", label="approved"),
        ),
    )


def test_snapshot_is_frozen_and_serializable() -> None:
    snapshot = make_machine().snapshot()
    with pytest.raises(FrozenInstanceError):
        cast("Any", snapshot).machine = "other"
    payload = json.loads(json.dumps(asdict(snapshot)))
    assert payload["states"][0]["checks"] == ["email field", "submit shown"]
    assert payload["transitions"][1]["target"] == "*"
    assert payload["near_miss_max_missing"] == 2


def test_snapshot_does_not_follow_later_mutation() -> None:
    machine = make_machine()
    snapshot = machine.snapshot()
    machine.states["form"].label = "Changed"
    machine.states["form"].transitions = {}
    assert snapshot.states[0].label == "Signup form"
    assert len(snapshot.transitions) == 3


def test_snapshot_rejects_mutated_incoherent_definition() -> None:
    machine = make_machine()
    machine.states["form"].transitions = {"nowhere": ""}
    with pytest.raises(ValueError):
        machine.snapshot()


def test_async_machine_snapshot_is_the_same_value() -> None:
    class Loading(AsyncState):
        name = "loading"
        transitions = {"ready": ""}

    class Ready(AsyncState):
        name = "ready"
        final = True

    snapshot = AsyncMachine("demo", states=[Loading(), Ready()], poll=0).snapshot()
    assert [state.name for state in snapshot.states] == ["loading", "ready"]
    assert snapshot.transitions == (
        TransitionSnapshot(source="loading", target="ready", label=""),
    )


def test_derived_identity_in_snapshot_and_diagrams() -> None:
    class HTTPResponse(State):
        final = True

    machine = Machine("demo", states=[HTTPResponse()], poll=0)
    state = machine.snapshot().states[0]
    assert (state.name, state.label) == ("HTTPResponse", "HTTPResponse")
    assert 'state "HTTPResponse" as HTTPResponse' in machine.to_mermaid()
    assert 'HTTPResponse [shape=doublecircle, label="HTTPResponse"]' in (
        machine.to_dot()
    )
    assert "HTTPResponse</text>" in machine.to_svg()


def test_async_instance_name_override_updates_snapshot_label() -> None:
    class HomePage(AsyncState):
        final = True

    state = HomePage()
    state.name = "custom"
    snapshot = AsyncMachine("demo", states=[state], poll=0).snapshot()
    assert snapshot.states[0].name == "custom"
    assert snapshot.states[0].label == "custom"
