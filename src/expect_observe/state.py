"""State definitions: the shared base, sync and async."""

import inspect
from collections.abc import Callable, Mapping
from typing import Any

from expect_observe.types import Detection, Done, Outcome

WILDCARD = "*"
"""Transition key permitting every valid destination state."""


def transition_allows(state: "_StateDefinition", target: str) -> bool:
    """Report whether ``state`` declares permission to reach ``target``.

    A named transition permits that destination. The ``"*"``
    transition permits every destination that exists in the machine:
    generic permission, as a popup returning to whichever state it
    interrupted needs. It does not make an unknown name valid.
    """
    return target in state.transitions or WILDCARD in state.transitions


def crosses_priority_level(
    states: Mapping[str, "_StateDefinition"], source: str, target: str
) -> bool:
    """Report whether a transition crosses priority levels.

    Priority is only an ordering, so the levels are relative: a
    modal above the screens it interrupts crosses a level going
    in and coming back, whatever the numbers are. Strict mode
    needs no declared edge for a crossing, and an observed
    crossing is never dynamic. Moving between states of equal
    priority stays on one level and keeps the declared-edge
    contract. Unknown names never cross.
    """
    return (
        source in states
        and target in states
        and states[source].priority != states[target].priority
    )


def transition_label(state: "_StateDefinition", target: str) -> str | None:
    """Return the diagram label declared for one real destination.

    A named transition wins over the wildcard, including when its
    label is empty. The wildcard label belongs to the generic
    permission itself, drawn once, not copied onto every destination
    it permits.
    """
    if target in state.transitions:
        return state.transitions[target] or None
    return None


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
            to diagram label. The label may be empty. The key
            ``"*"`` is generic permission to reach any valid state,
            for an interruptor such as a popup; a named target beside
            it keeps its own label, which wins in diagrams.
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
        reobserve_before_act: Whether ``detect()`` runs again right
            before ``act()`` in this state, aborting the action when
            the state no longer matches. ``None`` inherits the
            machine setting, which defaults to on. ``False`` turns
            it off for this state only, ``True`` turns it back on
            when the machine turned it off.
        priority: Precedence when several states match at once,
            an integer, default zero. Only the ordering matters:
            no value is special, negative values are allowed, and
            shifting every priority by the same amount changes
            nothing. The highest priority wins the tie before
            history and expectation, which is how a modal over a
            page is modeled: the page underneath still matches,
            and the modal on top is the observed state. A
            negative priority models the opposite, a background
            state that loses to every default state matching
            beside it. In strict mode a transition crossing
            priority levels needs no declared edge, because an
            overlay can interrupt any screen below it and return
            to any of them, while moving within one level keeps
            the declared-edge contract. Diagrams draw states
            above the lowest level as dashed side nodes instead
            of an edge to every state. Closing the overlay and
            returning ``None`` lets the next cycle observe the
            reality underneath with no bias.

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
    reobserve_before_act: bool | None = None
    priority: int = 0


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

        Keep it cheap and pure: it runs every cycle, and by default
        it runs again right before ``act()`` so a world that changed
        between observation and action aborts the action instead of
        acting on a stale state. A detector with side effects, or
        one that costs a network round trip, breaks that contract;
        turn the reobservation off for such a state with
        ``reobserve_before_act = False``.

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

    def act(self, world: Any, ctx: Any, /) -> Outcome:
        """Do this state's work and name the expected outcome.

        The default returns ``Done()``: a final state ends the job
        before ``act()`` would run, and a handoff state that only
        waits for a human pauses the job with no override either.

        Args:
            world: The observed object, with whatever API it offers.
            ctx: Context shared with detectors and actions.

        Returns:
            ``Expect(...)`` naming acceptable destinations,
            ``Stay()`` as sugar for expecting this state, ``Done()``
            to end or pause the job, or ``None``, including no
            return at all, when the action is self-contained and
            nothing is expected.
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

    async def act(self, world: Any, ctx: Any, /) -> Outcome:
        """Do this state's work and name the expected outcome.

        The contract mirrors :meth:`State.act`. The default returns
        ``Done()``.

        Args:
            world: The observed object, with whatever API it offers.
            ctx: Context shared with detectors and actions.

        Returns:
            ``Expect(...)`` naming acceptable destinations,
            ``Stay()`` as sugar for expecting this state, ``Done()``
            to end or pause the job, or ``None``, including no
            return at all, when the action is self-contained and
            nothing is expected.
        """
        return Done()


def _detect_arity(detect: Callable[..., Any]) -> int:
    """Count detector parameters: Moore takes one, Mealy takes two."""
    return len(inspect.signature(detect).parameters)
