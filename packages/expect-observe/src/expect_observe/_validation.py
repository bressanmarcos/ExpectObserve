"""Definition and run-argument validation, before any cycle runs."""

from collections.abc import Callable, Mapping
from typing import Any

from expect_observe.state import WILDCARD, StateDefinition
from expect_observe.types import StateName


def validate_run_args(poll: float, max_cycles: int | None) -> None:
    """Reject run arguments that cannot bound a stretch of cycles."""
    if max_cycles is not None and max_cycles < 1:
        raise ValueError("max_cycles must be positive or None")
    if poll < 0:
        raise ValueError("poll must not be negative")


def validate_states(
    states: list[StateDefinition],
    state_type: type[StateDefinition],
    perpetual: bool,
    machine_name: str,
) -> dict[StateName, StateDefinition]:
    """Validate state definitions and index them by name.

    Raises:
        ValueError: On the first definition that cannot run as
            declared, with a message naming the state and the
            problem.
    """
    state_kind = state_type.__name__
    if not states:
        raise ValueError(
            f"states must not be empty: pass at least one {state_kind} instance"
        )
    for state in states:
        if not isinstance(state, state_type):
            raise ValueError(
                f"states must be {state_kind} instances, for "
                f"example states=[Loading(), Ready()], got {state!r}: "
                "sync and async states do not mix in one machine"
            )
        if not isinstance(state.name, str) or not state.name:
            raise ValueError(
                f"{type(state).__name__} must set a non-empty name class attribute"
            )
        if state.name == WILDCARD:
            raise ValueError(
                f"state name {WILDCARD!r} is reserved for the wildcard "
                "transition permitting any valid destination"
            )
        if state.handoff and (not isinstance(state.need, str) or not state.need):
            raise ValueError(
                f"state {state.name!r}: a handoff state must declare "
                "what it needs in the need class attribute"
            )
        timeout = state.timeout
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or timeout <= 0
        ):
            raise ValueError(f"state {state.name!r}: timeout must be positive or None")
        if not isinstance(state.transitions, Mapping):
            raise ValueError(
                f"state {state.name!r}: transitions must be a mapping "
                "of target state name to diagram label"
            )
        reobserve = state.reobserve_before_act
        if reobserve is not None and not isinstance(reobserve, bool):
            raise ValueError(
                f"state {state.name!r}: reobserve_before_act must be "
                "True, False, or None to inherit the machine setting"
            )
        priority = state.priority
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise ValueError(
                f"state {state.name!r}: priority must be an integer; "
                "only the ordering matters, negative values included"
            )
        if isinstance(state.checks, str):
            raise ValueError(
                f"state {state.name!r}: checks must be a tuple of check labels"
            )
    by_name: dict[StateName, StateDefinition] = {}
    for state in states:
        if state.name in by_name:
            raise ValueError(f"duplicate state name: {state.name!r}")
        by_name[state.name] = state
    for state in states:
        for target in state.transitions:
            if target != WILDCARD and target not in by_name:
                raise ValueError(f"{state.name} -> {target}: unknown state")
    if not perpetual and not any(state.final for state in states):
        raise ValueError(
            f"machine {machine_name!r} has no final state: mark a state "
            "final=True or pass perpetual=True"
        )
    return by_name


def stop_requested(ctx: Any, should_stop: Callable[[], bool] | None) -> bool:
    """Report whether the caller asked the run to stop.

    The callable wins when given. Otherwise the signal may travel
    in the context: a truthy ``"should_stop"`` or ``"stop"`` key
    in a dict, or a truthy attribute of either name on an object.
    """
    if should_stop is not None and should_stop():
        return True
    if isinstance(ctx, Mapping):
        return bool(ctx.get("should_stop") or ctx.get("stop"))
    return bool(getattr(ctx, "should_stop", False) or getattr(ctx, "stop", False))


def validate_machine_args(
    name: str,
    mode: str,
    max_acts_per_state: int | None,
    unknown_grace_cycles: int,
    reobserve_before_act: bool = True,
    near_miss_max_missing: int = 1,
) -> None:
    """Reject machine arguments that cannot describe a bounded execution."""
    if not isinstance(name, str) or not name:
        raise ValueError("machine name must be a non-empty string")
    if mode not in ("lenient", "strict"):
        raise ValueError(f"mode must be 'lenient' or 'strict', got {mode!r}")
    if max_acts_per_state is not None and max_acts_per_state < 1:
        raise ValueError("max_acts_per_state must be positive or None")
    if not isinstance(reobserve_before_act, bool):
        raise ValueError("reobserve_before_act must be True or False")
    if (
        isinstance(unknown_grace_cycles, bool)
        or not isinstance(unknown_grace_cycles, int)
        or unknown_grace_cycles < 0
    ):
        raise ValueError("unknown_grace_cycles must be zero or positive")
    if (
        isinstance(near_miss_max_missing, bool)
        or not isinstance(near_miss_max_missing, int)
        or near_miss_max_missing < 0
    ):
        raise ValueError(
            "near_miss_max_missing must be zero or positive; zero turns near misses off"
        )
