"""Public value types: evidence, outcomes, and run results."""

from dataclasses import dataclass
from typing import Any, Literal

Mode = Literal["lenient", "strict"]
"""How ``run()`` treats undeclared destinations.

Lenient records them as dynamic transitions and follows reality.
Strict raises ``undeclared`` when an expectation names one, or when
observation after ``Expect`` or ``Stay`` lands outside both the
expected set and the declared transitions. A ``"*"`` transition
declares generic permission to reach any valid state, so strict
accepts every destination it covers while still rejecting an
expected name that is not a state in the machine. After ``None``
nothing was expected, so any destination is accepted in either mode.
"""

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


@dataclass(frozen=True)
class Expect:
    """Expected destinations: intent, to be confirmed by observation.

    One destination is the simple form, ``Expect("inbox")``. Several
    name a branch, ``Expect("inbox", "error")``: any of them confirms
    the expectation. The ``or`` operator combines expectations, so
    ``Expect("inbox") | Expect("error")`` is the same value. The set
    guides tie-breaking when several states match, and in strict mode
    every destination must be declared, by name or by the ``"*"``
    wildcard permitting any valid state, apart from the current state
    itself. The wildcard is permission; this expectation is intent,
    and a name that is not a state in the machine is still rejected.
    Expectation is not a promise of arrival: staying put, or
    landing on another declared transition, is accepted; timeout and
    act budget are what charge for waiting.

    Attributes:
        targets: Names of the acceptable destination states, in the
            order given, without duplicates.
    """

    targets: tuple[str, ...]

    def __init__(self, *targets: str) -> None:
        """Name one or more acceptable destination states."""
        if not targets:
            raise ValueError("Expect needs at least one target state")
        if not all(isinstance(target, str) and target for target in targets):
            raise ValueError("Expect targets must be non-empty state names")
        object.__setattr__(self, "targets", tuple(dict.fromkeys(targets)))

    @property
    def target(self) -> str:
        """The first expected destination, for the single-target form."""
        return self.targets[0]

    def __or__(self, other: object) -> "Expect":
        """Combine two expectations into one acceptable set."""
        if not isinstance(other, Expect):
            return NotImplemented
        return Expect(*self.targets, *other.targets)


@dataclass(frozen=True)
class Stay:
    """Expect to remain in the current state for another cycle.

    Exact sugar for ``Expect(current_state)``: the same tie-breaking
    bias in favor of the current state, the same self-edge in
    diagrams, and the same strict contract, where leaving for an
    undeclared destination is an ``undeclared`` anomaly. Leaving for
    a declared transition is a legitimate branch. The self-edge
    needs no declaration in ``transitions``. When the action is
    self-contained and nothing is expected, return ``None`` instead.
    """


@dataclass
class Done:
    """Signal that the machine is finished in the current state.

    In a ``handoff`` state this pauses the job instead of ending it:
    the machine declares what it needs and the caller decides how
    and how long to get it.
    """


Outcome = Expect | Stay | Done | None
"""What ``act()`` returns.

``Expect`` names acceptable destinations, ``Stay`` is sugar for
expecting the current state, ``Done`` ends or pauses the job, and
``None``, including falling off the end of ``act()`` with no return,
means nothing is expected: the action was self-contained and the
next cycle observes without bias, accepting any destination.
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
        expected: Expected destinations from the last action, if any.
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
    expected: tuple[str, ...] | None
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
