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


def test_empty_states_rejected():
    with pytest.raises(ValueError, match="states must not be empty"):
        Machine("demo", states=[])


def test_non_state_instance_rejected():
    with pytest.raises(ValueError, match="State instances"):
        Machine("demo", states=cast("list[State]", [object()]))


def test_state_class_instead_of_instance_rejected():
    with pytest.raises(ValueError, match="State instances"):
        Machine("demo", states=cast("list[State]", [Ready]))


def test_empty_machine_name_rejected():
    with pytest.raises(ValueError, match="machine name"):
        Machine("", states=[Ready()])


def test_state_without_name_rejected():
    with pytest.raises(ValueError, match="non-empty name"):
        Machine("demo", states=[Nameless()])


def test_duplicate_state_names_rejected():
    with pytest.raises(ValueError, match="duplicate state name"):
        Machine("demo", states=[Ready(), Ready()])


def test_transition_to_unknown_state_rejected():
    with pytest.raises(ValueError, match="dangling -> nowhere: unknown state"):
        Machine("demo", states=[Dangling()])


@pytest.mark.parametrize("state", [ZeroTimeout(), NegativeTimeout()])
def test_non_positive_timeout_rejected(state):
    with pytest.raises(ValueError, match="timeout must be positive or None"):
        Machine("demo", states=[state])


def test_no_final_state_rejected_outside_perpetual():
    with pytest.raises(ValueError, match="no final state"):
        Machine("demo", states=[NoFinal()])


def test_no_final_state_allowed_when_perpetual():
    machine = Machine("demo", states=[NoFinal()], perpetual=True)
    assert machine.perpetual is True


def test_transitions_must_be_a_mapping():
    with pytest.raises(ValueError, match="transitions must be a mapping"):
        Machine("demo", states=[ListTransitions()])


def test_checks_must_not_be_a_string():
    with pytest.raises(ValueError, match="checks must be a tuple"):
        Machine("demo", states=[StringChecks()])


def test_unknown_mode_rejected():
    with pytest.raises(ValueError, match="mode must be"):
        Machine("demo", states=[Ready()], mode=cast("Mode", "loose"))


def test_non_positive_act_budget_rejected():
    with pytest.raises(ValueError, match="max_acts_per_state"):
        Machine("demo", states=[Ready()], max_acts_per_state=0)


def test_states_indexed_by_name_in_order():
    machine = Machine("demo", states=[NoFinal(), Ready()])
    assert list(machine.states) == ["no_final", "ready"]
    assert isinstance(machine.states["ready"], Ready)
