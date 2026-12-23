"""Read-only access to the running machine from inside a state."""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from expect_observe.errors import NoActiveRun
from expect_observe.types import StateName

__all__ = ["Runtime", "get_runtime"]


@dataclass(frozen=True)
class Runtime:
    """A snapshot of the run, as the current cycle sees it.

    Returned by :func:`get_runtime` inside ``detect()`` and
    ``act()``. It is a frozen portrait, not the machine: a state can
    read where the run stands, and cannot write back into it, call
    it, or change an expectation from outside its own outcome.
    User data still belongs in ``ctx``, which the machine never
    touches.

    Attributes:
        state: Name of the state whose ``detect()`` or ``act()`` is
            running.
        previous: Last observed state before ``state``, when the
            run came from one. A popup state reads this to return
            where it interrupted. ``None`` at the start of an execution.
        expected: Destinations the last action expected, as a
            tuple, empty when nothing was expected. In ``act()``
            this is the expectation that was active entering the
            cycle, before the current outcome replaces it.
        cycle: Cycle number within this stretch of the execution, from 1.
            A continued handoff pause counts from 1 again.
        acts_in_state: Actions started in the current continuous
            stay in ``state``. In ``act()`` the current action is
            included, since its budget is already consumed. In
            ``detect()`` it counts the actions already started.
        seconds_in_state: Seconds since the observed transition
            into ``state``. Zero in ``detect()`` of a state the run
            has not entered yet.
    """

    state: StateName
    previous: StateName | None
    expected: tuple[StateName, ...]
    cycle: int
    acts_in_state: int
    seconds_in_state: float


_current: ContextVar[Runtime | None] = ContextVar(
    "expect_observe_runtime", default=None
)


def get_runtime() -> Runtime:
    """Return the runtime snapshot of the cycle now running.

    Call it from ``detect()``, from ``act()``, or from a helper
    they call: the snapshot travels with the execution context, so
    concurrent async machines each see their own, and no parameter
    has to be threaded through helper signatures. A state that
    never calls it stays pure and testable in isolation; a state
    that does declares the dependency by the call itself.

    Returns:
        The frozen :class:`Runtime` portrait of this cycle.

    Raises:
        NoActiveRun: Called outside a machine run, where there is
            no cycle to describe.
    """
    runtime = _current.get()
    if runtime is None:
        raise NoActiveRun(
            "get_runtime() called outside a machine run: "
            "it only describes a cycle while detect() or act() runs"
        )
    return runtime


@contextmanager
def runtime_scope(runtime: Runtime) -> Generator[None]:
    """Publish ``runtime`` for one detector or action call.

    The token restores exactly the previous value on exit, in
    ``finally`` order, so an exception or anomaly inside the call
    never leaks a snapshot into the next cycle, the next execution, or a
    machine running inside a callback.
    """
    token = _current.set(runtime)
    try:
        yield
    finally:
        _current.reset(token)
