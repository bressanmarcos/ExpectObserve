"""State machines that follow the observed state, not the assumed one.

You act, then observe: transitions are expectations confirmed by
evidence, and divergence is a named anomaly. The observed state is
always read from the world: each state confirms
itself through ``detect()``, ideally with several independent pieces of
evidence. A transition is never taken on faith. ``act()`` returns
``Expect(target)`` naming the expected state as a statement of intent,
and the transition only becomes real when the target state's
``detect()`` confirms it as the observed state on a later cycle.

A state is a subclass of :class:`State` declared at module level. Its
class attributes carry the definition: ``name``, ``label``, ``checks``,
``transitions``, ``timeout``, ``final``, and ``handoff``. A machine is
built from instances of those classes, typically by a thin builder
function that assembles a fresh :class:`Machine` on every call::

    def build_machine() -> Machine:
        return Machine("demo", states=[Loading(), Ready()])

A machine carries one job. A second ``run()`` raises
:class:`MachineAlreadyRan`: call the builder again for another job, so
state instances and their per-job fields start clean. The one pause
inside a job is a handoff: when a ``handoff`` state returns ``Done()``,
the machine declares a pause and what it needs, and the caller decides
the channel and the wait. Without an ``on_handoff`` callback the call
returns :class:`Paused` and :meth:`Machine.resume` continues the same
job on the same state instances once the human has acted; with one,
the callback resolves the pause inside the call. A job that ends
returns :class:`Finished`. The machine knows no channel and no human
time: it never messages anyone and never waits on a person by
itself. What a job learned about observed transitions survives
recreation through the optional ``store`` file.

Observation follows a uniqueness guard: exactly one candidate state may
match, or history must break the tie (last observed state, declared and
observed transitions, and the expected state from the last action). When
neither closes, observation raises :class:`Anomaly` instead of guessing.

Declared transitions feed diagrams and validation. Transitions that
happen without being declared are accepted in lenient mode, recorded,
and drawn dashed, so diagrams are built from what was declared and from
what was actually observed, optionally persisted between runs.

A ``detect(world)`` method is a Moore detector: world only. A
``detect(world, ctx)`` method is a Mealy detector: world plus input and
history from the context, such as a baseline measured before acting.
Some states, for example "sent and confirmed", cannot be observed from
the world alone and need that extra evidence.

The same definition runs synchronously through :class:`State` and
:class:`Machine`, or asynchronously through :class:`AsyncState` and
:class:`AsyncMachine`, for worlds whose API is async, such as
Playwright's async page. Both share one decision core: evidence
collection, acting, callbacks, and sleeping are the only loop-specific
parts, and sync and async states never mix in one machine.

A machine runs a finite task by default, ending at a final state or
``Done``. With ``perpetual=True`` it needs no final state: it keeps
observing and acting, resting in a state with ``Stay`` when there is
nothing to do, until the caller asks it to stop. That is still a
single run, one long one. The guards that bound a finite run can each
be turned off explicitly with ``None``.
"""

import asyncio
import inspect
import json
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from typing import Any, Literal, Self, cast

__all__ = [
    "Anomaly",
    "AsyncMachine",
    "AsyncState",
    "Detection",
    "Done",
    "Evidence",
    "Expect",
    "Finished",
    "Machine",
    "MachineAlreadyRan",
    "Mode",
    "ObservedEvidence",
    "Paused",
    "ResumeNotAllowed",
    "RunResult",
    "State",
    "Stay",
    "UnknownState",
    "__version__",
]

__version__ = "0.1.0"

logger = logging.getLogger(__name__)
"""Library logger: unknown episodes warn here without a callback."""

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


class Anomaly(Exception):
    """Observation or execution could not close deterministically.

    Attributes:
        kind: Machine-readable category, such as ``"unknown"``,
            ``"ambiguous"``, ``"timeout"``, ``"act_budget"``,
            ``"undeclared"``, or ``"max_cycles"``.
        detail: Human-readable context for the failure.
    """

    def __init__(self, kind: str, detail: str) -> None:
        """Create an anomaly.

        Args:
            kind: Machine-readable category.
            detail: Human-readable context.
        """
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail


class MachineAlreadyRan(RuntimeError):
    """A machine was asked to run a second time.

    A machine carries one job: its state instances carry per-job
    fields, and reusing them for another job would smuggle stale state
    into it. Build a fresh machine for another job, typically by
    calling the builder function that assembled this one again. The
    refusal also applies while the job is paused at a handoff: that
    pause continues through :meth:`Machine.resume` or
    :meth:`AsyncMachine.resume`, never a second
    ``run()``. Observed transitions learned by earlier jobs survive
    recreation through the ``store`` file, when one is configured.
    """


class ResumeNotAllowed(RuntimeError):
    """A machine was asked to resume without a handoff pause.

    ``resume()`` continues a job paused at a handoff state, and only
    that. Before any run, after a final state, after ``Done()`` in a
    state that is not a handoff, after an anomaly, and after a stop
    request, the job is over or never started: build a fresh machine
    through the builder for another job.
    """


class _StateDefinition:
    """Shared definition of one state, sync or async.

    Subclasses declare the definition in class attributes at module
    level. One instance serves the machine's whole job, so
    dependencies stored by ``__init__`` are available through
    ``self`` in ``detect()`` and ``act()``, and per-job fields start
    clean because each job gets fresh instances from the builder.

    Attributes:
        name: Unique state name. Explicit and required: the base
            default is empty and the machine rejects it at
            construction, so every subclass sets its own.
        label: Human-readable label used in diagrams. Empty means the
            name is shown instead.
        checks: Labels of the conditions ``detect()`` tests, in order,
            drawn in diagrams.
        transitions: Declared transitions, mapping target state name
            to diagram label. The label may be empty.
        timeout: Seconds allowed in this state before an anomaly, or
            ``None`` for no time limit, as a resting state in a
            perpetual machine needs.
        final: Whether reaching this state ends the job.
        handoff: Whether this state hands control back to a human.
            Returning ``Done()`` from a handoff state pauses the job:
            the call returns :class:`Paused` unless an ``on_handoff``
            callback resolves the pause, and ``resume()`` continues
            the same job later.
        need: What a handoff state needs from outside the machine,
            declared in plain words, such as ``"one-time code"``.
            Required when ``handoff`` is true and carried by
            :class:`Paused`. The machine declares the need only: the
            channel and the wait belong to the caller.

    The attributes are class-level definition. A parametrized state
    whose name or transitions vary per use may assign them on the
    instance in ``__init__`` instead; the machine reads them from
    the instance either way.
    """

    name: str = ""
    label: str = ""
    checks: tuple[str, ...] = ()
    transitions: Mapping[str, str] = {}
    timeout: float | None = 120.0
    final: bool = False
    handoff: bool = False
    need: str = ""


class State(_StateDefinition):
    """Base class for one synchronous state of a :class:`Machine`.

    Subclass it at module level, set the class attributes from
    :class:`_StateDefinition`, and override :meth:`detect` and
    :meth:`act`.
    """

    def detect(self, world: Any, /) -> Detection:
        """Report whether the world is in this state.

        The default never matches, so a state that forgets to override
        it surfaces as an ``unknown`` anomaly instead of matching by
        accident. Return a boolean for the simple form, or
        :data:`Evidence`, a mapping of check label to boolean, when
        the diagnosis matters: the state matches when the evidence is
        non-empty and every check is true. A boolean is normalized to
        one-check evidence named after the state.

        The parameters are positional, so a subclass may name the
        world after what it is, ``page`` or ``robot`` for example.

        A detector that also needs the run context is a Mealy
        detector: write ``detect(self, world, ctx=None)`` and the
        machine passes the context, decided from the signature. The
        default keeps the override compatible with type checkers,
        which reject a required parameter the base method lacks.

        Args:
            world: The observed object. The framework calls no method
                on it.

        Returns:
            A :data:`Detection`: whether the world is in this state,
            or named evidence.
        """
        return False

    def act(self, world: Any, ctx: Any, /) -> Expect | Stay | Done:
        """Do this state's work and name the expected outcome.

        The default returns ``Done()``: a final state ends the job
        before ``act()`` would run, and a handoff state that only
        waits for a human pauses the job with no override either.

        Args:
            world: The observed object, with whatever API it offers.
            ctx: Context shared with detectors and actions.

        Returns:
            ``Expect(target)`` naming the expected state, ``Stay()``
            to remain for another cycle, or ``Done()`` to end the job.
        """
        return Done()


class AsyncState(_StateDefinition):
    """Base class for one asynchronous state of an :class:`AsyncMachine`.

    The definition is the same class attributes as :class:`State`;
    only ``detect()`` and ``act()`` are coroutines, for worlds whose
    API is async. Sync and async states never mix in one machine.
    """

    async def detect(self, world: Any, /) -> Detection:
        """Report whether the world is in this state, asynchronously.

        The contract mirrors :meth:`State.detect`: a boolean, or
        :data:`Evidence` when the diagnosis matters, and a Mealy
        detector writes ``detect(self, world, ctx=None)``. The
        default never matches.

        Args:
            world: The observed object. The framework calls no method
                on it.

        Returns:
            A :data:`Detection`: whether the world is in this state,
            or named evidence.
        """
        return False

    async def act(self, world: Any, ctx: Any, /) -> Expect | Stay | Done:
        """Do this state's work and name the expected outcome.

        The contract mirrors :meth:`State.act`. The default returns
        ``Done()``.

        Args:
            world: The observed object, with whatever API it offers.
            ctx: Context shared with detectors and actions.

        Returns:
            ``Expect(target)`` naming the expected state, ``Stay()``
            to remain for another cycle, or ``Done()`` to end the job.
        """
        return Done()


@dataclass
class _RunState:
    """Mutable bookkeeping for one stretch of cycles.

    The loops own no decision state of their own: they collect
    evidence, act, and sleep, while the core reads and writes this.
    """

    last: str | None = None
    expected: str | None = None
    deadline: float | None = None
    acts: dict[str, int] = field(default_factory=dict)
    cycles: int = 0
    entered: bool = False
    unknown_cycles: int = 0
    unknown_episode: UnknownState | None = None


class _Core:
    """Pure decision core shared by the sync and async machines.

    The core never touches the world, never sleeps, and never calls
    a detector, an action, or a callback. A loop collects evidence
    and hands it over; the core returns decisions: the observed
    state, whether the job finished or paused, and the anomalies
    that bound a job. Validation, the store, diagrams, results, and
    the run-once and resume guards live here, in one copy. What
    stays in each loop is only what differs: collecting evidence,
    calling ``act()``, invoking ``on_handoff``, and sleeping.
    """

    def __init__(
        self,
        name: str,
        states: Iterable[_StateDefinition],
        state_type: type[_StateDefinition],
        state_kind: str,
        mode: Mode = "lenient",
        store: str | Path | None = None,
        max_acts_per_state: int | None = 20,
        perpetual: bool = False,
        unknown_grace_cycles: int = 3,
    ) -> None:
        """Create the core, validating the definition as machines do."""
        if not isinstance(name, str) or not name:
            raise ValueError("machine name must be a non-empty string")
        if mode not in ("lenient", "strict"):
            raise ValueError(f"mode must be 'lenient' or 'strict', got {mode!r}")
        if max_acts_per_state is not None and max_acts_per_state < 1:
            raise ValueError("max_acts_per_state must be positive or None")
        if (
            isinstance(unknown_grace_cycles, bool)
            or not isinstance(unknown_grace_cycles, int)
            or unknown_grace_cycles < 0
        ):
            raise ValueError("unknown_grace_cycles must be zero or positive")
        self.name = name
        self.mode = mode
        self.store = store
        self.max_acts_per_state = max_acts_per_state
        self.perpetual = perpetual
        self.unknown_grace_cycles = unknown_grace_cycles
        self._state_type = state_type
        self._state_kind = state_kind
        self.states = self._validate_states(list(states))
        self.evidence: ObservedEvidence = {}
        self.observed: dict[tuple[str, str], ObservedEntry] = self._load_observed()
        self._stored_unknown: list[dict[str, Any]] = self._load_unknown_episodes()
        self._unknown_episodes: list[UnknownState] = []
        self._ran = False
        self._paused_handoff: str | None = None
        self._resume_blocked_reason = "it has not run yet"

    def validate(self) -> None:
        """Check the state definitions again, as construction did."""
        self._validate_states(list(self.states.values()))

    def begin_run(self, poll: float, max_cycles: int | None) -> _RunState:
        """Spend the job and return fresh cycle bookkeeping."""
        if self._ran:
            hint = (
                "it is paused at a handoff: continue it with resume()"
                if self._paused_handoff is not None
                else "build a fresh machine for another job, for example "
                "by calling your builder function again"
            )
            raise MachineAlreadyRan(f"machine {self.name!r} has already run: {hint}")
        self._validate_run_args(poll, max_cycles)
        self.validate()
        self._ran = True
        return _RunState()

    def begin_resume(self, poll: float, max_cycles: int | None) -> _RunState:
        """Continue a handoff pause with fresh budget and clock."""
        if self._paused_handoff is None:
            raise ResumeNotAllowed(
                f"machine {self.name!r} cannot resume: "
                f"{self._resume_blocked_reason}. Only a job paused at "
                "a handoff state resumes; build a fresh machine "
                "through the builder for another job"
            )
        self._validate_run_args(poll, max_cycles)
        self.validate()
        paused = self._paused_handoff
        self._paused_handoff = None
        return _RunState(last=paused)

    def candidates_from_evidence(
        self, collected: Mapping[str, Detection | None]
    ) -> list[str]:
        """Turn collected detector results into matching state names.

        A ``None`` entry marks a detector that raised: it does not
        match. Named evidence is kept in :attr:`evidence`.
        """
        found = []
        self.evidence = {}
        for name in self.states:
            result = collected.get(name)
            if result is None:
                continue
            if isinstance(result, Mapping):
                evidence: Evidence = dict(result)
            else:
                evidence = {name: bool(result)}
            self.evidence[name] = evidence
            ok = bool(evidence) and all(evidence.values())
            if ok:
                found.append(name)
        return found

    def decide(self, cands: list[str], last: str | None, expected: str | None) -> str:
        """Decide the observed state from candidates and history.

        Exactly one candidate confirms itself. With several, history
        breaks the tie: candidates reachable from ``last`` by a
        declared or observed transition, or equal to ``last``, are
        kept; the expected state wins among them, and a single
        survivor becomes the observed state.
        """
        if not cands:
            raise Anomaly("unknown", "no detect() matched")
        if len(cands) == 1:
            return cands[0]
        reachable: set[str] = set()
        if last in self.states:
            reachable |= set(self.states[last].transitions)
            reachable |= {t for (f, t) in self.observed if f == last}
            reachable.add(last)
        narrowed = [c for c in cands if c in reachable]
        if expected is not None and expected in narrowed:
            return expected
        if len(narrowed) == 1:
            return narrowed[0]
        raise Anomaly("ambiguous", f"candidates={cands} last={last}")

    def observation(self, run: _RunState, cands: list[str]) -> str | UnknownState:
        """Decide one cycle's observation, with unknown grace.

        A valid candidate closes any unknown episode and is decided
        normally. No candidate consumes one grace cycle and returns
        the :class:`UnknownState` declaration for the loop to report
        once per episode; past the grace budget it raises the
        ``unknown`` anomaly with the evidence. Zero grace raises on
        the first unknown cycle.
        """
        if cands:
            if run.unknown_episode is not None:
                self._close_unknown_episode(run)
            return self.decide(cands, run.last, run.expected)
        run.unknown_cycles += 1
        unknown = UnknownState(
            previous=run.last,
            expected=run.expected,
            cycles=run.unknown_cycles,
            grace_cycles=self.unknown_grace_cycles,
            evidence={k: dict(v) for k, v in self.evidence.items()},
            message=self._unknown_message(run),
        )
        if run.unknown_episode is None:
            run.unknown_episode = unknown
        else:
            run.unknown_episode = unknown
        if run.unknown_cycles > self.unknown_grace_cycles:
            self._close_unknown_episode(run)
            raise Anomaly("unknown", unknown.message)
        return unknown

    def _unknown_message(self, run: _RunState) -> str:
        """Generic unknown explanation, evidence last, no domain words."""
        return (
            "No state matched the observed evidence "
            f"(previous={run.last!r}, expected={run.expected!r}, "
            f"unknown cycle {run.unknown_cycles} of "
            f"{self.unknown_grace_cycles} grace cycles). This is "
            "often a transient moment between modeled states that no "
            "state describes yet. Model the transient state, or "
            "raise unknown_grace_cycles if the gap is expected to "
            f"last longer. Evidence: {self.evidence}"
        )

    def _close_unknown_episode(self, run: _RunState) -> None:
        """Summarize and persist a finished unknown episode."""
        episode = run.unknown_episode
        if episode is None:
            return
        self._unknown_episodes.append(episode)
        self._stored_unknown.append(
            {
                "previous": episode.previous,
                "expected": episode.expected,
                "cycles": episode.cycles,
                "grace_cycles": episode.grace_cycles,
                "last_seen": time.time(),
            }
        )
        self._save_observed()
        run.unknown_episode = None
        run.unknown_cycles = 0
        # The world left the previous state for an unmodeled moment,
        # so re-entering any state starts its clock and budget fresh.
        run.entered = False
        run.deadline = None
        run.acts = {}

    def observe_decision(self, run: _RunState, current: str) -> None:
        """Record entering ``current``: transition, clock, budget."""
        if current == run.last and run.entered:
            return
        if run.last is not None and current != run.last:
            self._record(run.last, current)
        run.last = current
        run.entered = True
        run.expected = None
        timeout = self.states[current].timeout
        run.deadline = None if timeout is None else time.time() + timeout
        # The budget bounds one continuous stay in a state, so an
        # observed transition, and a resume, start a fresh count. A
        # perpetual machine cycling between states is bounded per
        # visit, never by its total history, and a handoff pause
        # never eats budget.
        run.acts[current] = 0

    def pre_act(
        self,
        run: _RunState,
        current: str,
        ctx: Any,
        should_stop: Callable[[], bool] | None,
    ) -> Finished | None:
        """Decide stop, final, timeout, and budget before ``act()``."""
        if self._stop_requested(ctx, should_stop):
            return self.finish(current, "the job was stopped")
        if self.states[current].final:
            return self.finish(current, f"the job ended at final state {current!r}")
        if run.deadline is not None and time.time() > run.deadline:
            raise Anomaly("timeout", f"stuck in {current}")
        run.acts[current] = run.acts.get(current, 0) + 1
        if (
            self.max_acts_per_state is not None
            and run.acts[current] > self.max_acts_per_state
        ):
            raise Anomaly(
                "act_budget",
                f"{current}: more than {self.max_acts_per_state} "
                "actions without an observed transition",
            )
        return None

    def act_decision(
        self, run: _RunState, current: str, result: Expect | Stay | Done
    ) -> RunResult | None:
        """Decide what an ``act()`` outcome means for the job.

        ``None`` means keep cycling. A :class:`Paused` is a declared
        handoff pause the loop may still resolve through its
        callback before recording it with :meth:`pause`.
        """
        state = self.states[current]
        if isinstance(result, Done):
            if state.handoff:
                return Paused(
                    state=current,
                    need=state.need,
                    unknown_episodes=tuple(self._unknown_episodes),
                )
            return self.finish(
                current,
                f"the job ended with Done in state {current!r}, "
                "which is not a handoff state",
            )
        if isinstance(result, Expect):
            if result.target not in state.transitions and self.mode == "strict":
                raise Anomaly(
                    "undeclared",
                    f"{current} -> {result.target} is not declared",
                )
            run.expected = result.target
        return None

    def pause(self, paused: Paused) -> Paused:
        """Record an unresolved handoff pause for a later resume."""
        self._paused_handoff = paused.state
        self._resume_blocked_reason = "the job is paused"
        return paused

    def handoff_resolved(self, run: _RunState) -> None:
        """Reset budget and clock after an inline handoff resolution."""
        run.entered = False
        run.expected = None
        run.deadline = None
        run.acts = {}

    def finish(self, current: str, reason: str) -> Finished:
        """End the job in ``current``, recording why resume is refused."""
        self._paused_handoff = None
        self._resume_blocked_reason = reason
        return Finished(state=current, unknown_episodes=tuple(self._unknown_episodes))

    def fail(self, exc: BaseException) -> None:
        """Record a terminal failure so resume is refused."""
        self._paused_handoff = None
        if isinstance(exc, Anomaly):
            self._resume_blocked_reason = f"the job ended in anomaly {exc.kind!r}"
        else:
            self._resume_blocked_reason = f"the job ended with {type(exc).__name__}"

    def edges(
        self,
    ) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
        """Return declared and dynamic edges.

        Returns:
            A pair of edge sets: declared transitions, and observed
            transitions that were never declared.
        """
        static = {(s.name, t) for s in self.states.values() for t in s.transitions}
        dynamic = {k for k, v in self.observed.items() if v.get("dynamic")}
        return static, dynamic

    def to_mermaid(self) -> str:
        """Render the machine as a Mermaid ``stateDiagram-v2``.

        Declared edges carry their labels, dynamic edges are annotated
        with their observed count, state labels and checks become
        aliases and notes, and final states point to ``[*]``.

        Returns:
            The diagram source.
        """
        static, dynamic = self.edges()
        lines = ["stateDiagram-v2"]
        for s in self.states.values():
            if s.label:
                lines.append(f'    state "{s.label}" as {s.name}')
            for check in s.checks:
                lines.append(f"    note right of {s.name}: {check}")
        for src, dst in sorted(static):
            label = self.states[src].transitions.get(dst)
            suffix = f" : {label}" if label else ""
            lines.append(f"    {src} --> {dst}{suffix}")
        for src, dst in sorted(dynamic - static):
            n = self.observed[(src, dst)]["count"]
            lines.append(f"    {src} --> {dst} : dynamic x{n}")
        if self._stored_unknown:
            lines.append('    state "Unknown (observed)" as unknown_observed')
            for src in sorted(self._unknown_previous()):
                lines.append(f"    {src} -.-> unknown_observed : unknown")
        for s in self.states.values():
            if s.final:
                lines.append(f"    {s.name} --> [*]")
        return "\n".join(lines)

    def to_dot(self) -> str:
        """Render the machine as a Graphviz DOT digraph.

        Final states are double circles and dynamic edges are dashed.

        Returns:
            The diagram source.
        """
        static, dynamic = self.edges()
        lines = [f'digraph "{self.name}" {{', "    rankdir=LR;"]
        for s in self.states.values():
            shape = "doublecircle" if s.final else "circle"
            lines.append(f"    {s.name} [shape={shape}];")
        for src, dst in sorted(static):
            lines.append(f"    {src} -> {dst};")
        for src, dst in sorted(dynamic - static):
            lines.append(f'    {src} -> {dst} [style=dashed, label="dynamic"];')
        if self._stored_unknown:
            lines.append(
                "    unknown_observed [shape=circle, style=dashed, "
                'label="unknown (observed)"];'
            )
            for src in sorted(self._unknown_previous()):
                lines.append(
                    f'    {src} -> unknown_observed [style=dashed, label="unknown"];'
                )
        lines.append("}")
        return "\n".join(lines)

    def to_svg(self) -> str:
        """Render the machine as a standalone SVG, no dependencies.

        Layout is deterministic: breadth-first layers starting from
        states with no incoming edge. Declared edges are solid, dynamic
        edges dashed with their observed count, and final states get a
        double border.

        Returns:
            The SVG document.
        """
        static, dynamic = self.edges()
        layers = self._layers(static | dynamic)
        pos: dict[str, tuple[int, int]] = {}
        for depth, names in enumerate(layers):
            for i, name in enumerate(names):
                pos[name] = (110 + depth * 210, 90 + i * 110)
        width = 110 + len(layers) * 210
        if self._stored_unknown:
            pos["unknown_observed"] = (width - 100, 90)
            width += 210
        height = 90 + max(len(layer) for layer in layers) * 110
        out = [
            f'<svg xmlns="http://www.w3.org/2000/svg" '
            f'viewBox="0 0 {width} {height}" font-family="sans-serif">',
            '<defs><marker id="arr" viewBox="0 0 10 10" refX="9" '
            'refY="5" markerWidth="7" markerHeight="7" '
            'orient="auto-start-reverse">'
            '<path d="M0,0 L10,5 L0,10 z" fill="#555"/></marker></defs>',
            f'<text x="30" y="36" font-size="20" font-weight="bold">'
            f"{escape(self.name)}</text>",
        ]
        for src, dst in sorted(static):
            out.append(
                self._svg_edge(
                    pos, src, dst, label=self.states[src].transitions.get(dst)
                )
            )
        for src, dst in sorted(dynamic - static):
            n = self.observed[(src, dst)]["count"]
            out.append(
                self._svg_edge(pos, src, dst, dashed=True, label=f"dynamic x{n}")
            )
        if self._stored_unknown:
            for src in sorted(self._unknown_previous()):
                if src in pos:
                    out.append(
                        self._svg_edge(
                            pos,
                            src,
                            "unknown_observed",
                            dashed=True,
                            label="unknown",
                        )
                    )
            x, y = pos["unknown_observed"]
            out.append(
                f'<rect x="{x - 85}" y="{y - 24}" width="170" '
                f'height="48" rx="14" fill="#fff8e1" stroke="#ef6c00" '
                f'stroke-width="2" stroke-dasharray="6,4"/>'
            )
            out.append(
                f'<text x="{x}" y="{y + 5}" font-size="14" '
                f'text-anchor="middle">Unknown (observed)</text>'
            )
        for name, s in self.states.items():
            x, y = pos[name]
            w = max(120, len(name) * 9 + 24)
            fill = "#e8f5e9" if s.final else "#e3f2fd"
            stroke = "#2e7d32" if s.final else "#1565c0"
            out.append(
                f'<rect x="{x - w // 2}" y="{y - 24}" width="{w}" '
                f'height="48" rx="14" fill="{fill}" '
                f'stroke="{stroke}" stroke-width="2"/>'
            )
            if s.final:
                out.append(
                    f'<rect x="{x - w // 2 + 5}" y="{y - 19}" '
                    f'width="{w - 10}" height="38" rx="10" '
                    f'fill="none" stroke="{stroke}"/>'
                )
            out.append(
                f'<text x="{x}" y="{y + 5}" font-size="14" '
                f'text-anchor="middle">{escape(s.label or name)}</text>'
            )
            for i, check in enumerate(s.checks):
                out.append(
                    f'<text x="{x}" y="{y + 42 + i * 15}" '
                    f'font-size="10" text-anchor="middle" '
                    f'fill="#666">✓ {escape(check)}</text>'
                )
        out.append("</svg>")
        return "\n".join(out)

    @staticmethod
    def _validate_run_args(poll: float, max_cycles: int | None) -> None:
        """Reject run arguments that cannot bound a stretch of cycles."""
        if max_cycles is not None and max_cycles < 1:
            raise ValueError("max_cycles must be positive or None")
        if poll < 0:
            raise ValueError("poll must not be negative")

    def _validate_states(
        self, states: list[_StateDefinition]
    ) -> dict[str, _StateDefinition]:
        """Validate state definitions and index them by name.

        Raises:
            ValueError: On the first definition that cannot run as
                declared, with a message naming the state and the
                problem.
        """
        if not states:
            raise ValueError(
                "states must not be empty: pass at least one "
                f"{self._state_kind} instance"
            )
        for state in states:
            if not isinstance(state, self._state_type):
                raise ValueError(
                    f"states must be {self._state_kind} instances, for "
                    f"example states=[Loading(), Ready()], got {state!r}: "
                    "sync and async states do not mix in one machine"
                )
            if not isinstance(state.name, str) or not state.name:
                raise ValueError(
                    f"{type(state).__name__} must set a non-empty name class attribute"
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
                raise ValueError(
                    f"state {state.name!r}: timeout must be positive or None"
                )
            if not isinstance(state.transitions, Mapping):
                raise ValueError(
                    f"state {state.name!r}: transitions must be a mapping "
                    "of target state name to diagram label"
                )
            if isinstance(state.checks, str):
                raise ValueError(
                    f"state {state.name!r}: checks must be a tuple of check labels"
                )
        by_name: dict[str, _StateDefinition] = {}
        for state in states:
            if state.name in by_name:
                raise ValueError(f"duplicate state name: {state.name!r}")
            by_name[state.name] = state
        for state in states:
            for target in state.transitions:
                if target not in by_name:
                    raise ValueError(f"{state.name} -> {target}: unknown state")
        if not self.perpetual and not any(state.final for state in states):
            raise ValueError(
                f"machine {self.name!r} has no final state: mark a state "
                "final=True or pass perpetual=True"
            )
        return by_name

    @staticmethod
    def _stop_requested(ctx: Any, should_stop: Callable[[], bool] | None) -> bool:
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

    def _record(self, src: str, dst: str) -> None:
        """Record an observed transition and persist it if configured."""
        key = (src, dst)
        entry = self.observed.get(key, {"count": 0})
        entry["count"] += 1
        entry["last_seen"] = time.time()
        entry["dynamic"] = dst not in self.states[src].transitions
        self.observed[key] = entry
        self._save_observed()

    def _unknown_previous(self) -> set[str]:
        """Previous states that led into a stored unknown episode."""
        return {
            str(episode["previous"])
            for episode in self._stored_unknown
            if episode.get("previous") in self.states
        }

    def _load_observed(self) -> dict[tuple[str, str], ObservedEntry]:
        """Load observed transitions from the store, if it exists."""
        if self.store and Path(self.store).exists():
            raw = json.loads(Path(self.store).read_text(encoding="utf-8"))
            observed: dict[tuple[str, str], ObservedEntry] = {}
            for key, value in raw.items():
                if key == "_unknown_episodes":
                    continue
                src, dst = key.split("->")
                observed[(src, dst)] = value
            return observed
        return {}

    def _load_unknown_episodes(self) -> list[dict[str, Any]]:
        """Load stored unknown episodes for the dashed diagram node."""
        if self.store and Path(self.store).exists():
            raw = json.loads(Path(self.store).read_text(encoding="utf-8"))
            episodes = raw.get("_unknown_episodes", [])
            if isinstance(episodes, list):
                return [e for e in episodes if isinstance(e, dict)]
        return []

    def _save_observed(self) -> None:
        """Persist observed transitions and unknown episodes."""
        if self.store:
            raw: dict[str, Any] = {
                f"{f}->{t}": v for (f, t), v in self.observed.items()
            }
            if self._stored_unknown:
                raw["_unknown_episodes"] = self._stored_unknown
            Path(self.store).write_text(json.dumps(raw, indent=2), encoding="utf-8")

    def _layers(self, edges: set[tuple[str, str]]) -> list[list[str]]:
        """Group states into breadth-first layers for the SVG layout."""
        incoming = {t for _, t in edges}
        roots = [n for n in self.states if n not in incoming] or [
            next(iter(self.states))
        ]
        depth = dict.fromkeys(roots, 0)
        queue = list(roots)
        while queue:
            cur = queue.pop(0)
            for src, dst in edges:
                if src == cur and dst not in depth:
                    depth[dst] = depth[cur] + 1
                    queue.append(dst)
        for name in self.states:
            depth.setdefault(name, max(depth.values(), default=0) + 1)
        layers: list[list[str]] = []
        for name, d in depth.items():
            while len(layers) <= d:
                layers.append([])
            layers[d].append(name)
        return layers

    def _svg_edge(
        self,
        pos: dict[str, tuple[int, int]],
        src: str,
        dst: str,
        dashed: bool = False,
        label: str | None = None,
    ) -> str:
        """Render one SVG edge between two positioned states."""
        x1, y1 = pos[src]
        x2, y2 = pos[dst]
        dash = ' stroke-dasharray="6,4"' if dashed else ""
        line = (
            f'<line x1="{x1 + 60}" y1="{y1}" x2="{x2 - 65}" y2="{y2}" '
            f'stroke="#555" stroke-width="1.6"{dash} '
            f'marker-end="url(#arr)"/>'
        )
        if label:
            line += (
                f'<text x="{(x1 + x2) // 2}" y="{(y1 + y2) // 2 - 6}" '
                f'font-size="11" text-anchor="middle" '
                f'fill="#555">{escape(label)}</text>'
            )
        return line


class _MachineBase:
    """Shared surface of both machines, delegating to the core.

    Attributes:
        name: Machine name, used as the diagram title.
        mode: ``"lenient"`` records undeclared transitions as dynamic;
            ``"strict"`` raises an anomaly for them.
        states: State instances by name, in the order given.
        store: Optional path of the JSON file holding observed
            transitions between jobs.
        max_acts_per_state: Budget of ``act()`` calls allowed in one
            state without an observed transition, or ``None`` for no
            budget, as a resting state in a perpetual machine needs.
        perpetual: Whether the machine runs without needing a final
            state, until the caller stops it.
        unknown_grace_cycles: Cycles with no matching state ridden
            through as a transient unknown before the ``unknown``
            anomaly. Zero raises on the first unknown cycle.
        observed: Recorded transitions keyed by ``(source, target)``.
        evidence: Named ``detect()`` evidence from the last observation,
            keyed by state name.
    """

    def __init__(
        self,
        name: str,
        states: Iterable[_StateDefinition],
        state_type: type[_StateDefinition],
        state_kind: str,
        mode: Mode = "lenient",
        store: str | Path | None = None,
        max_acts_per_state: int | None = 20,
        perpetual: bool = False,
        unknown_grace_cycles: int = 3,
    ) -> None:
        """Create the machine over a fresh decision core."""
        self._core = _Core(
            name,
            states,
            state_type,
            state_kind,
            mode=mode,
            store=store,
            max_acts_per_state=max_acts_per_state,
            perpetual=perpetual,
            unknown_grace_cycles=unknown_grace_cycles,
        )

    @property
    def name(self) -> str:
        """Machine name, used as the diagram title."""
        return self._core.name

    @property
    def mode(self) -> Mode:
        """How undeclared transitions are treated."""
        return self._core.mode

    @property
    def store(self) -> str | Path | None:
        """Path of the observed-transitions store, if configured."""
        return self._core.store

    @property
    def max_acts_per_state(self) -> int | None:
        """Act budget per continuous stay, or ``None`` when off."""
        return self._core.max_acts_per_state

    @property
    def unknown_grace_cycles(self) -> int:
        """Grace cycles for a transient unknown state."""
        return self._core.unknown_grace_cycles

    @property
    def perpetual(self) -> bool:
        """Whether the machine needs no final state."""
        return self._core.perpetual

    @property
    def states(self) -> dict[str, Any]:
        """State instances by name, in the order given."""
        return self._core.states

    @states.setter
    def states(self, value: dict[str, Any]) -> None:
        self._core.states = value

    @property
    def evidence(self) -> ObservedEvidence:
        """Named detector evidence from the most recent observation."""
        return self._core.evidence

    @evidence.setter
    def evidence(self, value: ObservedEvidence) -> None:
        self._core.evidence = value

    @property
    def observed(self) -> dict[tuple[str, str], ObservedEntry]:
        """Recorded transitions keyed by ``(source, target)``."""
        return self._core.observed

    @observed.setter
    def observed(self, value: dict[tuple[str, str], ObservedEntry]) -> None:
        self._core.observed = value

    def validate(self) -> Self:
        """Check the state definitions again, as construction did.

        Construction already validates, so this only matters after
        mutating ``states`` or a state's class attributes by hand.

        Returns:
            The machine itself, for chaining.

        Raises:
            ValueError: If a state definition cannot run as declared,
                for example a declared transition targeting an
                unknown state, or a sync state in an async machine.
        """
        self._core.validate()
        return self

    def edges(self) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
        """Return declared and dynamic edges.

        Returns:
            A pair of edge sets: declared transitions, and observed
            transitions that were never declared.
        """
        return self._core.edges()

    def to_mermaid(self) -> str:
        """Render the machine as a Mermaid ``stateDiagram-v2``.

        Declared edges carry their labels, dynamic edges are annotated
        with their observed count, state labels and checks become
        aliases and notes, and final states point to ``[*]``.

        Returns:
            The diagram source.
        """
        return self._core.to_mermaid()

    def to_dot(self) -> str:
        """Render the machine as a Graphviz DOT digraph.

        Final states are double circles and dynamic edges are dashed.

        Returns:
            The diagram source.
        """
        return self._core.to_dot()

    def to_svg(self) -> str:
        """Render the machine as a standalone SVG, no dependencies.

        Layout is deterministic: breadth-first layers starting from
        states with no incoming edge. Declared edges are solid, dynamic
        edges dashed with their observed count, and final states get a
        double border.

        Returns:
            The SVG document.
        """
        return self._core.to_svg()


def _detect_arity(detect: Callable[..., Any]) -> int:
    """Count detector parameters: Moore takes one, Mealy takes two."""
    return len(inspect.signature(detect).parameters)


class Machine(_MachineBase):
    """A synchronous state machine following the observed state.

    Build it from :class:`State` instances, typically in a builder
    function that returns a fresh machine per job, then call
    :meth:`run` once, plus :meth:`resume` after each handoff pause.
    Each cycle observes the current state from the world, records any
    transition from the previously observed state, and calls the
    current state's ``act(world, ctx)``. The framework never calls a
    method on ``world``: it only hands the object to state instances,
    which may use whatever API it offers. The machine follows
    observed reality, never what the last action assumed: an
    ``Expect`` names the expected state, and only observation makes
    it the observed state.
    """

    def __init__(
        self,
        name: str,
        states: Iterable[State],
        mode: Mode = "lenient",
        store: str | Path | None = None,
        max_acts_per_state: int | None = 20,
        perpetual: bool = False,
        unknown_grace_cycles: int = 3,
    ) -> None:
        """Create a machine from synchronous state instances.

        Args:
            name: Machine name, used as the diagram title.
            states: Instances of :class:`State` subclasses, each with
                a unique, non-empty ``name`` class attribute. Async
                states are refused: sync and async never mix.
            mode: ``"lenient"`` or ``"strict"`` handling of undeclared
                transitions.
            store: Optional JSON file path for observed transitions,
                loaded now and rewritten on each recorded transition.
                Recreated machines sharing a store keep what earlier
                jobs learned.
            max_acts_per_state: Budget of ``act()`` calls in one state
                without an observed transition, before an
                ``act_budget`` anomaly. ``None`` turns the budget off,
                for a perpetual machine resting with ``Stay``.
            unknown_grace_cycles: Cycles with no matching state
                ridden through as a transient unknown before the
                ``unknown`` anomaly. Zero disables grace.
            perpetual: Run without needing a final state. The job

                ends when the caller stops it, at a final state if one
                is reached, or on ``Done``. Guards stay as configured:
                turn each one off explicitly where resting is
                legitimate, with ``max_acts_per_state=None`` here,
                ``timeout=None`` on the resting state, and
                ``max_cycles=None`` on :meth:`run`.

        Raises:
            ValueError: If the definition cannot run as declared: an
                empty machine name, no states, a state that is not a
                :class:`State` instance, an empty or duplicated state
                name, a handoff state without ``need``, a transition
                to an unknown state, a timeout that is not positive
                or ``None``, no final state outside perpetual mode,
                an unknown mode, or a non-positive act budget.
        """
        super().__init__(
            name,
            states,
            State,
            "State",
            mode=mode,
            store=store,
            max_acts_per_state=max_acts_per_state,
            perpetual=perpetual,
            unknown_grace_cycles=unknown_grace_cycles,
        )

    def candidates(self, world: Any, ctx: Any = None) -> list[str]:
        """Return every state whose ``detect()`` matches the world.

        A state whose ``detect()`` raises is treated as not matching.
        Named evidence returned by ``detect()`` is kept in
        :attr:`evidence` for inspection.

        Args:
            world: The observed object passed to each ``detect()``.
                The framework calls no method on it.
            ctx: Context passed to Mealy detectors, ``detect(world,
                ctx)``. Moore detectors receive only the world.

        Returns:
            Matching state names, in the order states were given.
        """
        collected: dict[str, Detection | None] = {}
        for name, state in self.states.items():
            try:
                detect = cast("Callable[..., Any]", state.detect)
                if _detect_arity(detect) >= 2:
                    collected[name] = detect(world, ctx)
                else:
                    collected[name] = detect(world)
            except Exception:  # a raising detector simply does not match
                collected[name] = None
        return self._core.candidates_from_evidence(collected)

    def infer(
        self,
        world: Any,
        last: str | None = None,
        expected: str | None = None,
        ctx: Any = None,
    ) -> str:
        """Observe the current state. The world decides.

        Exactly one candidate confirms itself as the observed state.
        With several candidates, history breaks the tie: candidates
        reachable from ``last`` by a declared or observed transition,
        or equal to ``last``, are kept; the expected state wins among
        them, and a single survivor becomes the observed state.

        Args:
            world: The observed object passed to each ``detect()``.
            last: Last observed state, if any.
            expected: Expected state from the last action's ``Expect``,
                if any.
            ctx: Context passed to Mealy detectors.

        Returns:
            The observed state name.

        Raises:
            Anomaly: ``unknown`` when no detector matches, ``ambiguous``
                when history cannot break the tie.
        """
        return self._core.decide(self.candidates(world, ctx), last, expected)

    def observe(
        self,
        world: Any,
        last: str | None = None,
        expected: str | None = None,
        ctx: Any = None,
    ) -> str:
        """Return the observed state, applying the uniqueness guard.

        This is the preferred name for :meth:`infer`, kept as an alias
        so existing callers keep working. The expected state only
        guides tie-breaking: the observed state is what detection
        confirms in the world.

        Args:
            world: The observed object passed to each ``detect()``.
            last: Last observed state, if any.
            expected: Expected state from the last action's ``Expect``,
                if any.
            ctx: Context passed to Mealy detectors.

        Returns:
            The observed state name.

        Raises:
            Anomaly: ``unknown`` when no detector matches, ``ambiguous``
                when history cannot break the tie.
        """
        return self.infer(world, last, expected, ctx)

    def run(
        self,
        world: Any,
        ctx: Any,
        poll: float = 3.0,
        on_anomaly: Callable[[Anomaly], None] | None = None,
        max_cycles: int | None = 1000,
        should_stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        on_handoff: Callable[[Paused], bool] | None = None,
        on_unknown: Callable[[UnknownState], None] | None = None,
    ) -> RunResult:
        """Run cycles until a final state, ``Done``, a stop, or an anomaly.

        A machine carries one job: the job is spent the moment this
        method starts, even when it ends in an anomaly, and a second
        call raises :class:`MachineAlreadyRan`, including while the
        job is paused at a handoff. Build a fresh machine for another
        job, typically by calling the builder again. The pause inside
        the job continues through :meth:`resume`.

        Each cycle observes the current state, records the transition
        from the previously observed state, and calls ``act(world,
        ctx)``. An ``Expect`` result names the expected state: it
        guides the next observation and, in strict mode, must target
        a declared transition. ``Stay`` is a stuttering step that
        waits for the next cycle. ``Done`` ends the job, except in a
        ``handoff`` state, where it pauses the job: the machine
        declares the pause and the state's ``need``, and the caller
        decides the channel and the wait. Without ``on_handoff`` the
        call returns :class:`Paused` and :meth:`resume` continues
        later. With it, the callback resolves the pause inside this
        call. The machine knows no channel and no human time.

        A perpetual machine needs no final state: it cycles and rests
        until the caller stops it, still within this single job, with
        handoff pauses resumed the same way. The stop is checked
        after each observation, before ``act()``, so a stopped job
        returns :class:`Finished` in the last observed state and
        never acts on the way out. Anomalies raise in perpetual mode
        exactly as in a finite job.

        Args:
            world: The observed object passed to ``detect()`` and
                ``act()``. The framework calls no method on it: a
                browser page, a robot handle, a file, or an API
                client are all equally fine.
            ctx: Context shared with detectors and actions. A stop
                signal may travel in it: a truthy ``"should_stop"`` or
                ``"stop"`` key in a dict context, or a truthy
                ``should_stop`` or ``stop`` attribute on an object
                context, ends the job like ``should_stop`` does.
            poll: Seconds to pause between cycles, handed to
                ``sleep``.
            on_anomaly: Optional callback invoked with each observation
                anomaly before it is re-raised, for example to capture
                a screenshot for debugging.
            max_cycles: Hard cap on cycles before an anomaly. ``None``
                turns the cap off, for a perpetual job bounded by the
                stop signal instead.
            should_stop: Optional callable checked after each
                observation. Returning true ends the job cleanly.
                This is the normal way to stop a perpetual machine,
                for example from a signal handler flag or a queue
                shutdown.
            sleep: Pause callback called with ``poll`` seconds
                between cycles. The default is :func:`time.sleep`.
                Pass a world-specific pause when waiting must pump
                that world's event loop, for example a browser
                page's own timed wait. The framework itself knows
                no page API.
            on_handoff: Optional callback invoked with the
                :class:`Paused` declaration when a handoff state
                pauses the job. It owns the channel and the wait:
                message the human, block, poll, then put the answer
                where the states read it, usually ``ctx``, and return
                true to continue the job inside this call, with the
                act budget and timeout clock fresh and the state
                rediscovered by observation. Returning false leaves
                the job paused: this call returns the
                :class:`Paused` and :meth:`resume` continues later.
                Without a callback every handoff pause returns
                :class:`Paused` at once.
            on_unknown: Optional callback invoked once per unknown
                episode, on its first cycle, with the
                :class:`UnknownState` declaration. Without it the
                episode warns on the ``expect_observe`` logger. Either
                way the job rides through up to
                ``unknown_grace_cycles`` unknown cycles before the
                ``unknown`` anomaly.

        Returns:
            :class:`Finished` with the ending state, or
            :class:`Paused` with the handoff state and its declared
            need when the job paused there.

        Raises:
            MachineAlreadyRan: If this machine already ran, including
                while paused at a handoff.
            Anomaly: On unknown observation past the grace cycles,
                ambiguous observation, state timeout,
                act budget exhaustion, an undeclared transition in
                strict mode, or exceeding ``max_cycles``.
            ValueError: If ``max_cycles`` is not positive or ``poll``
                is negative.
        """
        run = self._core.begin_run(poll, max_cycles)
        return self._execute(
            world,
            ctx,
            poll,
            on_anomaly,
            max_cycles,
            should_stop,
            sleep,
            on_handoff,
            on_unknown,
            run,
        )

    def resume(
        self,
        world: Any,
        ctx: Any,
        poll: float = 3.0,
        on_anomaly: Callable[[Anomaly], None] | None = None,
        max_cycles: int | None = 1000,
        should_stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        on_handoff: Callable[[Paused], bool] | None = None,
        on_unknown: Callable[[UnknownState], None] | None = None,
    ) -> RunResult:
        """Continue a job paused at a handoff state.

        A handoff is a pause, not an ending: when a ``handoff``
        state's ``act()`` returns ``Done()``, the call returns
        :class:`Paused` declaring the state and its ``need``, and
        the caller does whatever the human step needs, such as
        collecting a code into ``ctx``, through whatever channel and
        wait it chooses. ``resume()`` then continues the same job on
        the same state instances, so what ``self`` carries survives
        the pause. Several handoffs in one job are fine: each pause
        takes its own ``resume()``, or an ``on_handoff`` callback
        resolves it inside the call.

        The first observation rediscovers the current state from the
        world instead of assuming the handoff state still holds, and
        a change since the pause is recorded as an observed
        transition from the handoff state, store included. The act
        budget and the state timeout clock start fresh, so time
        spent waiting on the human never counts against the job.

        Args:
            world: The observed object, as in :meth:`run`. It may be
                the same object or a fresh handle on the same world.
            ctx: Context shared with detectors and actions, usually
                the run context updated with the human input.
            poll: Seconds to pause between cycles, handed to
                ``sleep``.
            on_anomaly: Optional callback invoked with each observation
                anomaly before it is re-raised.
            max_cycles: Hard cap on cycles in this resumed stretch.
                ``None`` turns the cap off.
            should_stop: Optional callable checked after each
                observation. Returning true ends the job cleanly and
                forfeits any later resume.
            sleep: Pause callback called with ``poll`` seconds
                between cycles, as in :meth:`run`.
            on_handoff: Optional callback resolving a further handoff
                pause inside this call, as in :meth:`run`. Returning
                false, or no callback, returns :class:`Paused` again.
            on_unknown: Optional unknown-episode callback, as in
                :meth:`run`.

        Returns:
            :class:`Finished` with the ending state, or
            :class:`Paused` when the job pauses at the next handoff.

        Raises:
            ResumeNotAllowed: If the job is not paused at a handoff:
                it never ran, ended at a final state or ``Done``
                outside a handoff, raised an anomaly, or was stopped.
            Anomaly: As in :meth:`run`.
            ValueError: If ``max_cycles`` is not positive or ``poll``
                is negative. The pause survives a rejected argument.
        """
        run = self._core.begin_resume(poll, max_cycles)
        return self._execute(
            world,
            ctx,
            poll,
            on_anomaly,
            max_cycles,
            should_stop,
            sleep,
            on_handoff,
            on_unknown,
            run,
        )

    def _execute(
        self,
        world: Any,
        ctx: Any,
        poll: float,
        on_anomaly: Callable[[Anomaly], None] | None,
        max_cycles: int | None,
        should_stop: Callable[[], bool] | None,
        sleep: Callable[[float], None],
        on_handoff: Callable[[Paused], bool] | None,
        on_unknown: Callable[[UnknownState], None] | None,
        run: _RunState,
    ) -> RunResult:
        """Sync loop: collect evidence, act, callback, sleep.

        Every decision comes from the shared core; this loop only
        does what is synchronous by nature.
        """
        core = self._core
        try:
            while max_cycles is None or run.cycles < max_cycles:
                run.cycles += 1
                try:
                    observed = core.observation(run, self.candidates(world, ctx))
                except Anomaly as e:
                    if on_anomaly:
                        on_anomaly(e)
                    raise
                if isinstance(observed, UnknownState):
                    if observed.cycles == 1:
                        if on_unknown is not None:
                            on_unknown(observed)
                        else:
                            logger.warning("%s", observed.message)
                    sleep(poll)
                    continue
                current = observed
                core.observe_decision(run, current)
                finished = core.pre_act(run, current, ctx, should_stop)
                if finished is not None:
                    return finished
                decision = core.act_decision(
                    run, current, self.states[current].act(world, ctx)
                )
                if isinstance(decision, Paused):
                    if on_handoff is not None and on_handoff(decision):
                        core.handoff_resolved(run)
                        continue
                    return core.pause(decision)
                if decision is not None:
                    return decision
                sleep(poll)
            raise Anomaly("max_cycles", str(max_cycles))
        except BaseException as exc:
            core.fail(exc)
            raise


class AsyncMachine(_MachineBase):
    """An asynchronous state machine following the observed state.

    The async twin of :class:`Machine`, for worlds whose API is
    async, such as Playwright's async page: states subclass
    :class:`AsyncState` with coroutine ``detect()`` and ``act()``,
    the pause between cycles is an awaitable ``sleep`` defaulting to
    :func:`asyncio.sleep`, and ``on_handoff`` is an async callback.
    Everything else is the same job semantics, decided by the same
    core: one job per machine, handoff pauses, ``resume()``,
    perpetual mode, guards, store, and diagrams.

    Evidence collection is sequential by design: detectors run one
    at a time, in declaration order, so every piece of evidence in
    one observation comes from the same logical instant of the
    world instead of racing page mutations.
    """

    def __init__(
        self,
        name: str,
        states: Iterable[AsyncState],
        mode: Mode = "lenient",
        store: str | Path | None = None,
        max_acts_per_state: int | None = 20,
        perpetual: bool = False,
        unknown_grace_cycles: int = 3,
    ) -> None:
        """Create a machine from asynchronous state instances.

        Args:
            name: Machine name, used as the diagram title.
            states: Instances of :class:`AsyncState` subclasses, each
                with a unique, non-empty ``name`` class attribute.
                Sync states are refused: sync and async never mix.
            mode: ``"lenient"`` or ``"strict"`` handling of undeclared
                transitions.
            store: Optional JSON file path for observed transitions,
                as in :class:`Machine`.
            max_acts_per_state: Act budget per continuous stay, or
                ``None`` to turn it off, as in :class:`Machine`.
            perpetual: Run without needing a final state, as in
                :class:`Machine`.
            unknown_grace_cycles: Transient unknown grace, as in
                :class:`Machine`.

        Raises:
            ValueError: If the definition cannot run as declared, as
                in :class:`Machine`, including a sync state mixed in.
        """
        super().__init__(
            name,
            states,
            AsyncState,
            "AsyncState",
            mode=mode,
            store=store,
            max_acts_per_state=max_acts_per_state,
            perpetual=perpetual,
            unknown_grace_cycles=unknown_grace_cycles,
        )

    async def candidates(self, world: Any, ctx: Any = None) -> list[str]:
        """Return every state whose ``detect()`` matches the world.

        Detectors are awaited sequentially, in declaration order, so
        the evidence comes from one logical instant. A state whose
        ``detect()`` raises is treated as not matching. Named
        evidence is kept in :attr:`evidence` for inspection.

        Args:
            world: The observed object passed to each ``detect()``.
                The framework calls no method on it.
            ctx: Context passed to Mealy detectors, ``detect(world,
                ctx)``. Moore detectors receive only the world.

        Returns:
            Matching state names, in the order states were given.
        """
        collected: dict[str, Detection | None] = {}
        for name, state in self.states.items():
            try:
                detect = cast("Callable[..., Any]", state.detect)
                if _detect_arity(detect) >= 2:
                    collected[name] = await detect(world, ctx)
                else:
                    collected[name] = await detect(world)
            except Exception:  # a raising detector simply does not match
                collected[name] = None
        return self._core.candidates_from_evidence(collected)

    async def infer(
        self,
        world: Any,
        last: str | None = None,
        expected: str | None = None,
        ctx: Any = None,
    ) -> str:
        """Observe the current state. The world decides.

        The async twin of :meth:`Machine.infer`: the uniqueness guard
        and history tie-breaking are the shared core's decision over
        sequentially collected evidence.

        Args:
            world: The observed object passed to each ``detect()``.
            last: Last observed state, if any.
            expected: Expected state from the last action's ``Expect``,
                if any.
            ctx: Context passed to Mealy detectors.

        Returns:
            The observed state name.

        Raises:
            Anomaly: ``unknown`` when no detector matches, ``ambiguous``
                when history cannot break the tie.
        """
        return self._core.decide(await self.candidates(world, ctx), last, expected)

    async def observe(
        self,
        world: Any,
        last: str | None = None,
        expected: str | None = None,
        ctx: Any = None,
    ) -> str:
        """Return the observed state, applying the uniqueness guard.

        The async twin of :meth:`Machine.observe`, preferred name
        for :meth:`infer`.

        Args:
            world: The observed object passed to each ``detect()``.
            last: Last observed state, if any.
            expected: Expected state from the last action's ``Expect``,
                if any.
            ctx: Context passed to Mealy detectors.

        Returns:
            The observed state name.

        Raises:
            Anomaly: ``unknown`` when no detector matches, ``ambiguous``
                when history cannot break the tie.
        """
        return await self.infer(world, last, expected, ctx)

    async def run(
        self,
        world: Any,
        ctx: Any,
        poll: float = 3.0,
        on_anomaly: Callable[[Anomaly], None] | None = None,
        max_cycles: int | None = 1000,
        should_stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        on_handoff: Callable[[Paused], Awaitable[bool]] | None = None,
        on_unknown: Callable[[UnknownState], Awaitable[None]] | None = None,
    ) -> RunResult:
        """Run cycles until a final state, ``Done``, a stop, or an anomaly.

        The async twin of :meth:`Machine.run`, with the same job
        semantics: one job per machine, a second call raises
        :class:`MachineAlreadyRan` even while paused, handoff states
        pause with a declared need, and perpetual mode rests until
        stopped. Only the loop differs: evidence, actions, the
        handoff callback, and sleeping are awaited.

        Args:
            world: The observed object passed to ``detect()`` and
                ``act()``. The framework calls no method on it.
            ctx: Context shared with detectors and actions, including
                the stop signal keys and attributes of
                :meth:`Machine.run`.
            poll: Seconds to pause between cycles, handed to
                ``sleep``.
            on_anomaly: Optional callback invoked with each observation
                anomaly before it is re-raised.
            max_cycles: Hard cap on cycles before an anomaly. ``None``
                turns the cap off.
            should_stop: Optional callable checked after each
                observation. Returning true ends the job cleanly.
            sleep: Awaitable pause callback called with ``poll``
                seconds between cycles. The default is
                :func:`asyncio.sleep`. Pass a world-specific pause
                when waiting must pump that world's event loop.
            on_handoff: Optional async callback invoked with the
                :class:`Paused` declaration when a handoff state
                pauses the job. It owns the channel and the wait and
                returns true to continue inside this call, or false
                to stay paused for :meth:`resume`. Without a callback
                every handoff pause returns :class:`Paused` at once.
            on_unknown: Optional async callback invoked once per
                unknown episode, on its first cycle, as in
                :meth:`Machine.run`. Without it the episode warns on
                the ``expect_observe`` logger.

        Returns:
            :class:`Finished` with the ending state, or
            :class:`Paused` with the handoff state and its declared
            need when the job paused there.

        Raises:
            MachineAlreadyRan: If this machine already ran, including
                while paused at a handoff.
            Anomaly: As in :meth:`Machine.run`.
            ValueError: If ``max_cycles`` is not positive or ``poll``
                is negative.
        """
        run = self._core.begin_run(poll, max_cycles)
        return await self._execute(
            world,
            ctx,
            poll,
            on_anomaly,
            max_cycles,
            should_stop,
            sleep,
            on_handoff,
            on_unknown,
            run,
        )

    async def resume(
        self,
        world: Any,
        ctx: Any,
        poll: float = 3.0,
        on_anomaly: Callable[[Anomaly], None] | None = None,
        max_cycles: int | None = 1000,
        should_stop: Callable[[], bool] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        on_handoff: Callable[[Paused], Awaitable[bool]] | None = None,
        on_unknown: Callable[[UnknownState], Awaitable[None]] | None = None,
    ) -> RunResult:
        """Continue a job paused at a handoff state.

        The async twin of :meth:`Machine.resume`: the same job
        continues on the same state instances, the first observation
        rediscovers the current state, a change since the pause is
        recorded from the handoff state, and the act budget and
        timeout clock start fresh.

        Args:
            world: The observed object, as in :meth:`run`.
            ctx: Context shared with detectors and actions, usually
                updated with the human input.
            poll: Seconds to pause between cycles, handed to
                ``sleep``.
            on_anomaly: Optional callback invoked with each observation
                anomaly before it is re-raised.
            max_cycles: Hard cap on cycles in this resumed stretch.
                ``None`` turns the cap off.
            should_stop: Optional callable checked after each
                observation. Returning true ends the job cleanly and
                forfeits any later resume.
            sleep: Awaitable pause callback, as in :meth:`run`.
            on_handoff: Optional async callback resolving a further
                handoff pause inside this call, as in :meth:`run`.
            on_unknown: Optional async unknown-episode callback, as
                in :meth:`run`.

        Returns:
            :class:`Finished` with the ending state, or
            :class:`Paused` when the job pauses at the next handoff.

        Raises:
            ResumeNotAllowed: If the job is not paused at a handoff.
            Anomaly: As in :meth:`run`.
            ValueError: If ``max_cycles`` is not positive or ``poll``
                is negative. The pause survives a rejected argument.
        """
        run = self._core.begin_resume(poll, max_cycles)
        return await self._execute(
            world,
            ctx,
            poll,
            on_anomaly,
            max_cycles,
            should_stop,
            sleep,
            on_handoff,
            on_unknown,
            run,
        )

    async def _execute(
        self,
        world: Any,
        ctx: Any,
        poll: float,
        on_anomaly: Callable[[Anomaly], None] | None,
        max_cycles: int | None,
        should_stop: Callable[[], bool] | None,
        sleep: Callable[[float], Awaitable[None]],
        on_handoff: Callable[[Paused], Awaitable[bool]] | None,
        on_unknown: Callable[[UnknownState], Awaitable[None]] | None,
        run: _RunState,
    ) -> RunResult:
        """Async loop: collect evidence, act, callback, sleep.

        Every decision comes from the shared core; this loop only
        does what is asynchronous by nature. Evidence collection is
        sequential, in declaration order.
        """
        core = self._core
        try:
            while max_cycles is None or run.cycles < max_cycles:
                run.cycles += 1
                try:
                    observed = core.observation(run, await self.candidates(world, ctx))
                except Anomaly as e:
                    if on_anomaly:
                        on_anomaly(e)
                    raise
                if isinstance(observed, UnknownState):
                    if observed.cycles == 1:
                        if on_unknown is not None:
                            await on_unknown(observed)
                        else:
                            logger.warning("%s", observed.message)
                    await sleep(poll)
                    continue
                current = observed
                core.observe_decision(run, current)
                finished = core.pre_act(run, current, ctx, should_stop)
                if finished is not None:
                    return finished
                decision = core.act_decision(
                    run, current, await self.states[current].act(world, ctx)
                )
                if isinstance(decision, Paused):
                    if on_handoff is not None and await on_handoff(decision):
                        core.handoff_resolved(run)
                        continue
                    return core.pause(decision)
                if decision is not None:
                    return decision
                await sleep(poll)
            raise Anomaly("max_cycles", str(max_cycles))
        except BaseException as exc:
            core.fail(exc)
            raise
