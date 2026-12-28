"""Construction validation: bad definitions fail before any run."""

from typing import cast

import pytest

from expect_observe import Machine, Mode, State


class Ready(State):
    name = "ready"
    final = True

    def detect(self, world):
        return True


class Nameless(State):
    final = True

    def detect(self, world):
        return True


class Dangling(State):
    name = "dangling"
    transitions = {"nowhere": ""}
    final = True

    def detect(self, world):
        return True


class NoFinal(State):
    name = "no_final"

    def detect(self, world):
        return True


class ZeroTimeout(State):
    name = "zero_timeout"
    timeout = 0
    final = True

    def detect(self, world):
        return True


class NegativeTimeout(State):
    name = "negative_timeout"
    timeout = -1.0
    final = True

    def detect(self, world):
        return True


class ListTransitions(State):
    name = "list_transitions"
    transitions = cast("dict[str, str]", ["ready"])
    final = True

    def detect(self, world):
        return True


class StringChecks(State):
    name = "string_checks"
    checks = cast("tuple[str, ...]", "ready screen shown")
    final = True

    def detect(self, world):
        return True


def test_empty_sync_machine_constructs_and_observes_unknown():
    from expect_observe import Anomaly

    machine = Machine("demo", states=[], poll=0, unknown_grace_cycles=0)
    with pytest.raises(Anomaly) as excinfo:
        machine.run(None, None)
    assert excinfo.value.kind == "unknown"


def test_empty_async_machine_constructs_and_observes_unknown():
    import asyncio

    from expect_observe import Anomaly, AsyncMachine

    machine = AsyncMachine("demo", states=[], poll=0, unknown_grace_cycles=0)

    async def run() -> None:
        with pytest.raises(Anomaly) as excinfo:
            await machine.run(None, None)
        assert excinfo.value.kind == "unknown"

    asyncio.run(run())


def test_non_state_instance_rejected():
    with pytest.raises(ValueError, match="State instances"):
        Machine("demo", states=cast("list[State]", [object()]), poll=0)


def test_state_class_instead_of_instance_rejected():
    with pytest.raises(ValueError, match="State instances"):
        Machine("demo", states=cast("list[State]", [Ready]), poll=0)


def test_empty_machine_name_rejected():
    with pytest.raises(ValueError, match="machine name"):
        Machine("", states=[Ready()], poll=0)


def test_state_without_name_is_derived():
    machine = Machine("demo", states=[Nameless()], poll=0)
    assert machine.states["Nameless"].label == "Nameless"


@pytest.mark.parametrize(
    ("class_name", "name", "label"),
    [
        ("HomePage", "HomePage", "HomePage"),
        ("HTTPResponse", "HTTPResponse", "HTTPResponse"),
        ("Verify2FA", "Verify2FA", "Verify2FA"),
    ],
)
@pytest.mark.parametrize("async_state", [False, True])
def test_identity_derived_from_class_name(class_name, name, label, async_state):
    from expect_observe import AsyncMachine, AsyncState

    state_type, machine_type = (
        (AsyncState, AsyncMachine) if async_state else (State, Machine)
    )
    state = type(class_name, (state_type,), {"final": True})()
    machine = machine_type("demo", states=[state], poll=0)
    assert state.name == name
    assert state.label == label
    assert machine.states[name] is state


def test_explicit_fields_are_independent_and_subclasses_derive_their_own():
    class ParentState(State):
        name = "custom"
        label = "Custom"
        final = True

    class ChildState(ParentState):
        pass

    class NamedState(ParentState):
        name = "named"

    class LabeledState(ParentState):
        label = "Named label"

    assert (ChildState.name, ChildState.label) == ("ChildState", "ChildState")
    assert (NamedState.name, NamedState.label) == ("named", "named")
    assert (LabeledState.name, LabeledState.label) == (
        "LabeledState",
        "Named label",
    )

    child = ChildState()
    child.name = "instance_name"
    child.label = "Instance label"
    machine = Machine("demo", states=[child], poll=0)
    assert machine.states["instance_name"].label == "Instance label"


@pytest.mark.parametrize("field", ["name", "label"])
@pytest.mark.parametrize("value", ["", " ", None, 42])
@pytest.mark.parametrize("instance_override", [False, True])
@pytest.mark.parametrize("async_state", [False, True])
def test_explicit_invalid_identity_is_rejected(
    field, value, instance_override, async_state
):
    from expect_observe import AsyncMachine, AsyncState

    state_type, machine_type = (
        (AsyncState, AsyncMachine) if async_state else (State, Machine)
    )
    attributes = {"final": True}
    if not instance_override:
        attributes[field] = value
    state = type("InvalidState", (state_type,), attributes)()
    if instance_override:
        setattr(state, field, value)
    with pytest.raises(ValueError, match=f"non-empty {field}"):
        machine_type("demo", states=[state], poll=0)


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("async_state", [False, True])
def test_duplicate_derived_and_explicit_names_rejected(explicit, async_state):
    from expect_observe import AsyncMachine, AsyncState

    state_type, machine_type = (
        (AsyncState, AsyncMachine) if async_state else (State, Machine)
    )
    first = type("HomePage", (state_type,), {"final": True})()
    attrs = {"final": True}
    if explicit:
        attrs["name"] = "HomePage"
    second = type("OtherPage" if explicit else "HomePage", (state_type,), attrs)()
    with pytest.raises(ValueError, match="duplicate state name: 'HomePage'"):
        machine_type("demo", states=[first, second], poll=0)


def test_duplicate_state_names_rejected():
    with pytest.raises(ValueError, match="duplicate state name"):
        Machine("demo", states=[Ready(), Ready()], poll=0)


def test_transition_to_unknown_state_rejected():
    with pytest.raises(ValueError, match="dangling -> nowhere: unknown state"):
        Machine("demo", states=[Dangling()], poll=0)


@pytest.mark.parametrize("state", [ZeroTimeout(), NegativeTimeout()])
def test_non_positive_timeout_rejected(state):
    with pytest.raises(ValueError, match="timeout must be positive or None"):
        Machine("demo", states=[state], poll=0)


def test_no_final_state_stops_cleanly():
    machine = Machine("demo", states=[NoFinal()], poll=0, should_stop=lambda: True)
    assert machine.run(None, None).state == "no_final"


def test_perpetual_interface_is_removed():
    import inspect

    from expect_observe import AsyncMachine

    assert "perpetual" not in inspect.signature(Machine).parameters
    assert "perpetual" not in inspect.signature(AsyncMachine).parameters
    assert not hasattr(Machine("demo", states=[], poll=0), "perpetual")


def test_transitions_must_be_a_mapping():
    with pytest.raises(ValueError, match="transitions must be a mapping"):
        Machine("demo", states=[ListTransitions()], poll=0)


def test_checks_must_not_be_a_string():
    with pytest.raises(ValueError, match="checks must be a tuple"):
        Machine("demo", states=[StringChecks()], poll=0)


def test_unknown_mode_rejected():
    with pytest.raises(ValueError, match="mode must be"):
        Machine("demo", states=[Ready()], mode=cast("Mode", "loose"), poll=0)


def test_non_positive_act_budget_rejected():
    with pytest.raises(ValueError, match="max_acts_per_state"):
        Machine("demo", states=[Ready()], max_acts_per_state=0, poll=0)


def test_states_indexed_by_name_in_order():
    machine = Machine("demo", states=[NoFinal(), Ready()], poll=0)
    assert list(machine.states) == ["no_final", "ready"]
    assert isinstance(machine.states["ready"], Ready)


def test_identity_values_with_internal_spaces_are_valid():
    class CustomState(State):
        name = "custom state"
        label = "Human readable label"
        final = True

    machine = Machine("demo", states=[CustomState()], poll=0)
    snapshot = machine.snapshot()
    assert list(machine.states) == ["custom state"]
    assert snapshot.states[0].label == "Human readable label"
