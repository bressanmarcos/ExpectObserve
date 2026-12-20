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

StateName = str
"""Name of a state, as declared in its ``name`` attribute.

A plain alias for ``str``, so signatures say where a string is a
state name and where it is a label, a message, or a machine name.
It carries no validation: a name that is not a state in the
machine is rejected where it always was, at construction or by
strict observation.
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

ObservedEvidence = dict[StateName, Evidence]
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

    targets: tuple[StateName, ...]

    def __init__(self, *targets: StateName) -> None:
        """Name one or more acceptable destination states."""
        if not targets:
            raise ValueError("Expect needs at least one target state")
        if not all(isinstance(target, str) and target for target in targets):
            raise ValueError("Expect targets must be non-empty state names")
        object.__setattr__(self, "targets", tuple(dict.fromkeys(targets)))

    @property
    def target(self) -> StateName:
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

    In a ``handoff`` state this pauses the execution instead of ending it:
    the machine declares what it needs and the caller decides how
    and how long to get it.
    """


Outcome = Expect | Stay | Done | None
"""What ``act()`` returns.

``Expect`` names acceptable destinations, ``Stay`` is sugar for
expecting the current state, ``Done`` ends or pauses the execution, and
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

    previous: StateName | None
    expected: tuple[StateName, ...] | None
    cycles: int
    grace_cycles: int
    evidence: ObservedEvidence
    message: str


@dataclass(frozen=True)
class NearMiss:
    """A state that almost matched one observation.

    At least one of its named checks held and at most
    ``near_miss_max_missing`` failed, so the state has a real
    relation to the observed evidence and the gap is nameable:
    a wrong guard, a changed world, or a signal that has not
    arrived yet, each asking for a different fix. A detector
    returning a plain boolean never appears here: normalized to
    one check, a false result held nothing. Observation anomalies
    carry these in :attr:`Anomaly.near_misses`, fewest missing
    first, declaration order breaking ties, so the summary reads
    without scanning the raw evidence of every state.

    Attributes:
        state: Name of the state that almost matched.
        missing: Labels of its checks that did not hold, in the
            order the detector returned them.
    """

    state: StateName
    missing: tuple[str, ...]


@dataclass(frozen=True)
class Finished:
    """The execution ended in ``state``. There is nothing to continue.

    Attributes:
        state: Name of the state the execution ended in: a final state, a
            state whose ``act()`` returned ``Done()`` outside a
            handoff, or the observed state when a stop was requested.
        unknown_episodes: Summary of unknown episodes the execution rode
            through within the grace budget, oldest first.
    """

    state: StateName
    unknown_episodes: tuple[UnknownState, ...] = ()


@dataclass(frozen=True)
class Paused:
    """The execution paused at a handoff state, waiting on the caller.

    The machine declares the pause and the need; the caller decides
    the channel and the wait, then continues the same execution by
    calling ``run()`` again, unless an ``on_handoff`` callback already
    resolved the pause inside the call.

    Attributes:
        state: Name of the handoff state the execution paused in.
        need: What the state declared it needs from outside the
            machine, such as a one-time code typed by a human. The
            machine does not know how the caller obtains it.
        unknown_episodes: Summary of unknown episodes the execution rode
            through within the grace budget, oldest first.
    """

    state: StateName
    need: str
    unknown_episodes: tuple[UnknownState, ...] = ()


RunResult = Finished | Paused
"""What ``run()`` returns: ended, or paused at a handoff."""


@dataclass(frozen=True)
class StateSnapshot:
    """One declared state, as plain serializable data.

    Part of :class:`MachineSnapshot`: the declared shape of a
    state without the state instance, its detector, or its action,
    so a consumer can draw, audit, or store the definition without
    knowing the machine that produced it.

    Attributes:
        name: State name.
        label: Diagram label. Empty means the name is shown instead.
        checks: Labels of the conditions ``detect()`` tests, in
            declaration order.
        priority: Precedence when several states match. Only the
            ordering matters, negatives allowed, no value special.
        final: Whether reaching this state ends the execution.
        handoff: Whether this state hands control back to a human.
    """

    name: StateName
    label: str
    checks: tuple[str, ...]
    priority: int
    final: bool
    handoff: bool


@dataclass(frozen=True)
class TransitionSnapshot:
    """One declared transition, as plain serializable data.

    Attributes:
        source: Name of the state declaring the transition.
        target: Destination state name, or ``"*"`` for the wildcard
            generic permission to reach any valid state. The
            wildcard is permission, not a destination, and never
            expands into one transition per state.
        label: Diagram label declared for the transition, possibly
            empty.
    """

    source: StateName
    target: StateName
    label: str


@dataclass(frozen=True)
class MachineSnapshot:
    """The declared shape of a machine, as plain serializable data.

    ``machine.snapshot()`` returns this frozen value: states and
    declared transitions with their labels, plus the configuration
    a consumer of the definition needs. It carries no state
    instance, detector, action, world, or context, and
    ``json.dumps(asdict(snapshot))`` serializes it as it stands,
    so tests, diagrams, auditors, and watchers consume the same
    data without knowing the machine, and the machine knows none
    of them. It is a portrait of the definition at call time:
    mutating a state afterwards does not change a snapshot already
    taken, and observed or dynamic transitions are not in it, only
    declared ones.

    Attributes:
        machine: Machine name.
        mode: ``"lenient"`` or ``"strict"`` handling of undeclared
            transitions.
        perpetual: Whether the machine runs without needing a
            final state.
        near_miss_max_missing: Most failed checks a state may have
            and still be named a near miss, given at least one
            check held. Zero means near misses are off.
        states: Declared states, in declaration order.
        transitions: Declared transitions, grouped by source state
            in declaration order, wildcard permission included as
            a ``"*"`` target.
    """

    machine: str
    mode: Mode
    perpetual: bool
    near_miss_max_missing: int
    states: tuple[StateSnapshot, ...]
    transitions: tuple[TransitionSnapshot, ...]


ObservationKind = Literal["confirmed", "unknown", "ambiguous"]
"""What one observation decided, derived from its candidates.

No candidate survived tie-breaking is ``"unknown"``, exactly one
is ``"confirmed"``, and several still tied is ``"ambiguous"``.
It is a reading of :attr:`Observation.candidates`, never a second
fact stored beside them, so the two cannot disagree.
"""


@dataclass(frozen=True)
class Observation:
    """One observation, reported through ``on_observe`` every cycle.

    Handed to the caller after the evidence is decided and before
    ``act()`` runs, so a watcher can show the current state, or
    the lack of one, without waiting for the cycle to finish.
    Every observation reports, confirmed or not: the candidates
    that survived priority, history, and expectation say which.
    None survived is an unknown turn, exactly one is the
    confirmed state, and several still tied is an ambiguous turn.
    It is a portrait of that instant: reobservation before
    ``act()`` may still find a confirmed state gone and abort the
    action, and a final state, a stop, a guard, or an anomaly may
    keep ``act()`` from running at all. Names and booleans only,
    never the world or the context.

    Attributes:
        machine: Name of the machine that observed.
        cycle: Cycle number in this stretch of the execution, from 1.
            Continuing a handoff pause starts a new stretch, so
            numbering restarts.
        candidates: States still in the tie after priority,
            history, and expectation broke it as far as they
            could, in declaration order. Empty is unknown, one is
            confirmed, several is ambiguous. A state whose
            detector matched but lost the tie is not here; its
            evidence still is.
        evidence: Named evidence from every state at observation,
            keyed by state name. A state whose detector raised has
            no entry.
        expected: Destinations the previous action expected when
            the cycle started, or ``None`` when nothing was
            expected.
        near_misses: States that almost matched this observation,
            fewest missing checks first, as on an ``unknown`` or
            ``ambiguous`` anomaly. Present on confirmed turns too,
            so a watcher reads the same diagnosis either way.
    """

    machine: str
    cycle: int
    candidates: tuple[StateName, ...]
    evidence: ObservedEvidence
    expected: tuple[StateName, ...] | None
    near_misses: tuple[NearMiss, ...] = ()

    @property
    def observed(self) -> StateName | None:
        """The confirmed state, or ``None`` when none confirmed.

        Derived from the candidates: exactly one candidate is the
        observed state, and an unknown or ambiguous turn confirms
        no state, so it invents none here either.
        """
        return self.candidates[0] if len(self.candidates) == 1 else None

    @property
    def kind(self) -> ObservationKind:
        """``"unknown"``, ``"confirmed"``, or ``"ambiguous"``.

        Calculated from the candidate count, never stored, so it
        cannot disagree with the candidates it summarizes.
        """
        if not self.candidates:
            return "unknown"
        if len(self.candidates) == 1:
            return "confirmed"
        return "ambiguous"


@dataclass(frozen=True)
class Cycle:
    """One turn of the loop, reported through ``on_cycle``.

    The library hands this value to the caller and keeps nothing:
    writing a journal, in JSONL or any other format, rotating it,
    and shipping it anywhere are the caller's job, in the caller's
    application. The record carries names, booleans, durations, and
    error type names only, never the world, the context, or an
    exception message, so it is safe to log by construction. The
    sequence of ``evidence`` and ``expected`` over an execution is enough
    to replay the observation decision offline, in a test, without
    the world; there is no replay function, the data is the format.

    Attributes:
        machine: Name of the machine that ran the cycle.
        cycle: Cycle number in this stretch of the execution, from 1.
            Continuing a handoff pause starts a new stretch, so
            numbering restarts.
        observed: State confirmed by observation this cycle, or
            ``None`` when no state was confirmed: an unknown cycle,
            or an observation anomaly such as ``ambiguous``.
        matched: States whose ``detect()`` matched, before
            priority, history, and expectation broke any tie, in
            declaration order. Unlike
            :attr:`Observation.candidates`, a state that lost the
            tie is still here.
        evidence: Named evidence from every state at observation,
            keyed by state name. A state whose detector raised has
            no entry; see ``detector_errors``. A check that failed
            by one condition stays readable here, including on the
            cycle that went unknown or ambiguous.
        expected: Destinations the previous action expected when
            the cycle started, or ``None`` when nothing was
            expected.
        outcome: What the cycle did, as a plain string so a journal
            line needs no formatting: ``"expect:a,b"`` naming the
            expected destinations, ``"stay"``, ``"done"``,
            ``"none"`` when ``act()`` returned ``None``, and
            ``"aborted"`` when reobservation found the state gone
            and the action never ran. ``None`` means ``act()`` did
            not run at all: a final state, a stop, an unknown
            cycle, or an anomaly before the action. An ``act()``
            return outside the outcome types reads
            ``"invalid:<TypeName>"`` on the cycle that then raises.
        detect_ms: Milliseconds each detector took, keyed by state
            name, naming a slow detector without a timeout per
            check. Reobservation before ``act()`` adds its time to
            the observed state's entry.
        detector_errors: State name to exception type name for
            detectors that raised, during observation or
            reobservation. A raising detector does not match; this
            is where that stops being silent.
        act_ms: Milliseconds ``act()`` took, or ``None`` when it
            did not run.
    """

    machine: str
    cycle: int
    observed: StateName | None
    matched: tuple[StateName, ...]
    evidence: ObservedEvidence
    expected: tuple[StateName, ...] | None
    outcome: str | None
    detect_ms: dict[StateName, float]
    detector_errors: dict[StateName, str]
    act_ms: float | None


def outcome_label(outcome: Outcome) -> str:
    """Name an ``act()`` outcome for a cycle record.

    A string, not the typed value: ``"none"`` for an action that
    expected nothing must stay distinct from no action at all,
    which the record spells ``None``, and a journal line should
    serialize without the caller formatting anything.
    """
    if outcome is None:
        return "none"
    if isinstance(outcome, Expect):
        return "expect:" + ",".join(outcome.targets)
    if isinstance(outcome, Stay):
        return "stay"
    if isinstance(outcome, Done):
        return "done"
    return f"invalid:{type(outcome).__name__}"
