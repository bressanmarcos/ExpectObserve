"""State definitions: the shared base, sync and async."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Generic, TypeVar, overload

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from expect_observe.types import Detection, Outcome, StateName

WILDCARD = "*"
"""Transition key permitting every valid destination state."""
W = TypeVar("W")
C = TypeVar("C")


class StateDefinition:
    """Shared definition of one state, sync or async.

    Subclasses declare the definition in class attributes at module
    level. One instance serves the machine's whole execution, so
    dependencies stored by ``__init__`` are available through
    ``self`` in ``detect()`` and ``act()``, and per-execution fields start
    clean because each execution gets fresh instances from the builder.

    Attributes:
        name: Unique state name, defaulting to the exact concrete class
            name unless explicitly set.
        label: Diagram label, defaulting to the resolved name unless
            explicitly set. An instance-level name override also
            updates this default.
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
        final: Whether observing this state ends the execution. A
            final state has no ``act()``: the execution ends before
            one would run, so defining it is rejected.
        handoff: Whether observing this state pauses the execution,
            handing control to the caller: the call returns
            :class:`Paused` unless an ``on_handoff`` callback
            resolves the pause, and ``run()`` continues the same
            execution later, observing again. Like a final state, a
            handoff state has no ``act()``. Its name and label say
            what is missing; a Mealy detector, ``detect(world,
            ctx)``, matches while it is missing, and a sibling state
            matching once it arrived does the work.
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
            history and expectation. A negative priority models
            the opposite, a background state that loses to every
            default state matching beside it. In strict mode a
            transition crossing priority needs no declared edge,
            because a higher-priority state can interrupt any
            lower-priority state and return to any of them, while
            equal priority keeps the declared-edge contract.
            Diagrams draw states above the lowest priority as
            dashed side nodes instead of an edge to every state.
            Finishing the higher-priority state and returning
            ``None`` lets the next cycle observe the remaining
            reality with no bias.

    The attributes are class-level definition. A parametrized state
    whose name or transitions vary per use may assign them on the
    instance in ``__init__`` instead; the machine reads them from
    the instance either way.
    """

    name: StateName = ""
    label: str = ""
    _label_is_derived = False
    checks: tuple[str, ...] = ()
    transitions: Mapping[StateName, str] = {}
    timeout: float | None = 120.0
    final: bool = False
    handoff: bool = False
    reobserve_before_act: bool | None = None
    priority: int = 0

    def __init_subclass__(cls, **kwargs: object) -> None:
        """Derive each undeclared identity field from this subclass."""
        super().__init_subclass__(**kwargs)
        if "name" not in cls.__dict__:
            cls.name = cls.__name__
        cls._label_is_derived = "label" not in cls.__dict__
        if cls._label_is_derived:
            cls.label = cls.name

    def __setattr__(self, name: str, value: object) -> None:
        """Keep an omitted label aligned with an instance name override."""
        object.__setattr__(self, name, value)
        if (
            name == "name"
            and type(self)._label_is_derived
            and "label" not in self.__dict__
        ):
            object.__setattr__(self, "label", value)


class State(StateDefinition, Generic[W, C]):
    """Base class for one synchronous state of a :class:`Machine`.

    Subclass it at module level, set the class attributes from
    :class:`StateDefinition`, and override :meth:`detect` and
    :meth:`act`.
    """

    @overload
    def detect(self, world: W, /) -> Detection: ...
    @overload
    def detect(self, world: W, ctx: C, /) -> Detection: ...
    def detect(self, world: W, ctx: C | None = None, /) -> Detection:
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
            world: The observed object.
            ctx: Context shared with detectors and actions of all
                states.

        Returns:
            A :data:`Detection`: whether the world is in this state,
            or named evidence.
        """
        return False

    def act(self, world: W, ctx: C, /) -> Outcome:
        """Do this state's work and name the expected outcome.

        The default does nothing and expects nothing, so a state
        that only waits for the world to move needs no override.
        Final and handoff states never act: observing them ends or
        pauses the execution, so they must not override this.

        Args:
            world: The observed object, with whatever API it offers.
            ctx: Context shared with detectors and actions of all
                states of the machine.

        Returns:
            ``Expect(...)`` naming acceptable destinations,
            ``Stay()`` as sugar for expecting this state, or
            ``None``, including no return at all, when the action is
            self-contained and nothing is expected.
        """
        return None


class AsyncState(StateDefinition, Generic[W, C]):
    """Base class for one asynchronous state of an :class:`AsyncMachine`.

    The definition is the same class attributes as :class:`State`;
    only ``detect()`` and ``act()`` are coroutines, for worlds whose
    API is async. Sync and async states never mix in one machine.
    """

    @overload
    async def detect(self, world: W, /) -> Detection: ...
    @overload
    async def detect(self, world: W, ctx: C, /) -> Detection: ...
    async def detect(self, world: W, ctx: C | None = None, /) -> Detection:
        """Report whether the world is in this state, asynchronously.

        The contract mirrors :meth:`State.detect`: a boolean, or
        :data:`Evidence` when the diagnosis matters, and a Mealy
        detector writes ``detect(self, world, ctx)``. The
        default never matches.

        Args:
            world: The observed object. The framework calls no method
                on it.
            ctx: Context shared with detectors and actions of all
                states of the machine.

        Returns:
            A :data:`Detection`: whether the world is in this state,
            or named evidence.
        """
        return False

    async def act(self, world: W, ctx: C, /) -> Outcome:
        """Do this state's work and name the expected outcome.

        The contract mirrors :meth:`State.act`. The default does
        nothing and expects nothing.

        Args:
            world: The observed object, with whatever API it offers.
            ctx: Context shared with detectors and actions.

        Returns:
            ``Expect(...)`` naming acceptable destinations,
            ``Stay()`` as sugar for expecting this state, or
            ``None``, including no return at all, when the action is
            self-contained and nothing is expected.
        """
        return None


def move_allowed(
    states: Mapping[StateName, StateDefinition],
    source: StateName,
    target: StateName,
) -> bool:
    """Report whether ``source -> target`` is legitimate without an expectation.

    It is when ``source`` declares the destination, by name or by the
    ``"*"`` wildcard, or when the move crosses priority. Strict mode
    accepts such a move, and an observed one is never dynamic.
    ``source`` must be a state of the machine.
    """
    return _transition_allows(states[source], target) or _crosses_priority(
        states, source, target
    )


def _transition_allows(state: StateDefinition, target: StateName) -> bool:
    """Report whether ``state`` declares permission to reach ``target``.

    A named transition permits that destination. The ``"*"``
    transition permits every destination that exists in the machine:
    generic permission, as a popup returning to whichever state it
    interrupted needs. It does not make an unknown name valid.
    """
    return target in state.transitions or WILDCARD in state.transitions


def _crosses_priority(
    states: Mapping[StateName, StateDefinition],
    source: StateName,
    target: StateName,
) -> bool:
    """Report whether a transition crosses priority.

    Priority is only an ordering, so the comparison is relative:
    a higher-priority state crosses priority going in and coming
    back, whatever the numbers are. Strict mode needs no declared
    edge for a crossing, and an observed crossing is never
    dynamic. Moving between states of equal priority keeps the
    declared-edge contract. Unknown names never cross.
    """
    return (
        source in states
        and target in states
        and states[source].priority != states[target].priority
    )


def transition_label(state: StateDefinition, target: StateName) -> str | None:
    """Return the diagram label declared for one real destination.

    A named transition wins over the wildcard, including when its
    label is empty. The wildcard label belongs to the generic
    permission itself, drawn once, not copied onto every destination
    it permits.
    """
    if target in state.transitions:
        return state.transitions[target] or None
    return None


def detect_arity(detect: Callable[..., Detection]) -> int:
    """Count detector parameters: Moore takes one, Mealy takes two."""
    return len(inspect.signature(detect).parameters)
