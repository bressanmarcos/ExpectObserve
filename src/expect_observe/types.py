"""Public value types: evidence, outcomes, and run results."""

from dataclasses import dataclass
from typing import Any, Literal

Mode = Literal["lenient", "strict"]
"""How ``run()`` treats an ``Expect`` towards an undeclared target."""

ObservedEntry = dict[str, Any]
"""One recorded transition: count, last_seen timestamp, dynamic flag."""

Evidence = dict[str, bool]
"""Named evidence from one state: check label to whether it held.

A state matches when its evidence is non-empty and every check is
true. Return this from ``detect()`` when the diagnosis matters: a
failed check stays readable in the machine evidence, in unknown
episodes, and in anomaly messages.
"""

Detection = bool | Evidence
"""What ``detect()`` returns: a plain boolean, or named evidence.

The boolean is the simple form for a state with one obvious signal.
The machine normalizes it internally to one-check evidence named
after the state, so aggregated evidence always has the same shape.
"""

ObservedEvidence = dict[str, Evidence]
"""Evidence from every state in one observation, keyed by state name."""


@dataclass
class Expect:
    """The expected state: intent, to be confirmed by observation.

    Attributes:
        target: Name of the expected state the action aims to reach.
    """

    target: str


@dataclass
class Stay:
    """Remain in the observed state for another cycle.

    In formal terms this is a stuttering step: a cycle passes and the
    observed state does not change.
    """


@dataclass
class Done:
    """Signal that the machine is finished in the current state.

    In a ``handoff`` state this pauses the job instead of ending it:
    the machine declares what it needs and the caller decides how
    and how long to get it.
    """


@dataclass(frozen=True)
class UnknownState:
    """One episode where no state matched the observed evidence.

    The machine declares the fact and the evidence; whether the
    moment is transient, and what to do about it, belongs to the
    caller and to the model. See ``unknown_grace_cycles`` on the
    machine constructors.

    Attributes:
        previous: Last observed state before the episode, if any.
        expected: Expected state from the last action, if any.
        cycles: Unknown cycles in the episode so far. In a result
            summary this is the episode total; in the ``on_unknown``
            callback it is 1, the first cycle.
        grace_cycles: Grace budget the machine was configured with.
        evidence: Named detector evidence from the unknown cycle,
            keyed by state name.
        message: Generic explanation naming the fact, the likely
            transient cause, and the two ways forward, with the
            evidence at the end.
    """

    previous: str | None
    expected: str | None
    cycles: int
    grace_cycles: int
    evidence: ObservedEvidence
    message: str


@dataclass(frozen=True)
class Finished:
    """The job ended in ``state``. There is nothing to resume.

    Attributes:
        state: Name of the state the job ended in: a final state, a
            state whose ``act()`` returned ``Done()`` outside a
            handoff, or the observed state when a stop was requested.
        unknown_episodes: Summary of unknown episodes the job rode
            through within the grace budget, oldest first.
    """

    state: str
    unknown_episodes: tuple[UnknownState, ...] = ()


@dataclass(frozen=True)
class Paused:
    """The job paused at a handoff state, waiting on the caller.

    The machine declares the pause and the need; the caller decides
    the channel and the wait, then continues the same job with
    :meth:`Machine.resume` or
    :meth:`AsyncMachine.resume`, unless an ``on_handoff`` callback already
    resolved the pause inside the call.

    Attributes:
        state: Name of the handoff state the job paused in.
        need: What the state declared it needs from outside the
            machine, such as a one-time code typed by a human. The
            machine does not know how the caller obtains it.
        unknown_episodes: Summary of unknown episodes the job rode
            through within the grace budget, oldest first.
    """

    state: str
    need: str
    unknown_episodes: tuple[UnknownState, ...] = ()


RunResult = Finished | Paused
"""What ``run()`` and ``resume()`` return: ended, or paused at a handoff."""
