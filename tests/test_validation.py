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


def test_state_without_name_rejected():
    with pytest.raises(ValueError, match="non-empty name"):
        Machine("demo", states=[Nameless()], poll=0)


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
