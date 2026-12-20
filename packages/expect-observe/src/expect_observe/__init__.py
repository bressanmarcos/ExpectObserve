"""State machines that follow the observed state, not the assumed one.

You act, then observe: transitions are expectations confirmed by
evidence, and divergence is a named anomaly. The observed state is
always read from the world: each state confirms
itself through ``detect()``, ideally with several independent pieces of
evidence. A transition is never taken on faith. ``act()`` returns
``Expect(...)`` naming acceptable destinations as a statement of intent,
and the transition only becomes real when the target state's
``detect()`` confirms it as the observed state on a later cycle.

A state is a subclass of :class:`State` declared at module level. Its
class attributes carry the definition: ``name``, ``label``, ``checks``,
``transitions``, ``timeout``, ``final``, and ``handoff``. A machine is
built from instances of those classes, typically by a thin builder
function that assembles a fresh :class:`Machine` on every call::

    def build_machine() -> Machine:
        return Machine("demo", states=[Loading(), Ready()])

A machine carries one execution. A second ``run()`` raises
:class:`MachineAlreadyRan`: call the builder again for another execution, so
state instances and their per-execution fields start clean. The one pause
inside an execution is a handoff: when a ``handoff`` state returns ``Done()``,
the machine declares a pause and what it needs, and the caller decides
the channel and the wait. Without an ``on_handoff`` callback the call
returns :class:`Paused` and :meth:`Machine.resume` continues the same
execution on the same state instances once the human has acted; with one,
the callback resolves the pause inside the call. An execution that ends
returns :class:`Finished`. The machine knows no channel and no human
time: it never messages anyone and never waits on a person by
itself. What an execution learned about observed transitions survives
recreation through the optional ``store`` file.

Observation follows a uniqueness guard: exactly one candidate state may
match, or history must break the tie (last observed state, declared and
observed transitions, and the expected state from the last action). When
neither closes, observation raises :class:`Anomaly` instead of guessing.
That anomaly names its near misses: states with at least one check held
and at most ``near_miss_max_missing`` failed, default one, with the
labels that did not hold, so a state that failed by one condition reads
without scanning the raw evidence of every state.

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
Playwright's async page. Both run the same loop and decision core:
only the driver differs, calling detectors, ``act()``, callbacks, and
sleep directly or awaiting them. Sync and async states never mix in
one machine.

Inside ``detect()`` and ``act()``, :func:`get_runtime` returns a
frozen :class:`Runtime` snapshot of the cycle: the state running,
the previous observed state, the expected destinations, the cycle
number, and how long and how many actions the current stay has
taken. It is a portrait to read, never the machine to write to, and
outside a run it raises :class:`NoActiveRun`. A popup state uses it
to return where it interrupted without bookkeeping in ``ctx``,
which stays entirely the caller's.

``machine.snapshot()`` returns the declared shape as a frozen
:class:`MachineSnapshot`: states, declared transitions with labels,
and the configuration a consumer of the definition needs, plain
serializable data with no state instance in it. Tests, diagrams,
auditors, and watchers consume that value without knowing the
machine, and the machine knows none of them.

A machine is observable. ``machine.on_observe(callback)`` and its
siblings, ``on_cycle``, ``on_unknown``, ``on_anomaly``, and
``on_handoff``, subscribe a callback and return the function that
unsubscribes it. Subscribers stay across ``run()`` and ``resume()``
and are called in registration order. By default a subscriber's
exception is logged and ignored; one subscribed with
``suppress=False`` stops the run, after every subscriber of the
event ran, with :class:`CallbackFailed`, raised from an
``ExceptionGroup`` of what the strict subscribers raised. An async machine runs all
subscribers of an event concurrently with ``asyncio.gather``.

``on_observe`` reports every observation as a frozen
:class:`Observation` after the evidence is decided and before
``act()`` runs, for a watcher that should not wait for the cycle to
finish. The surviving candidates say which turn it was: none is
unknown, one is the confirmed state, and several still tied is
ambiguous, with evidence and near misses attached either way.

``on_cycle`` reports every turn of the loop as a frozen
:class:`Cycle`: observed state, matched states, evidence,
expectation, outcome, detector times and error type names, and
action time, on unknown, aborted, final, paused, and anomaly cycles
alike. What to do with it, such as writing a journal, belongs to
the caller; the library opens no file, and without a subscriber
nothing is timed or built.

``dashboard=True`` on ``run()`` or ``resume()`` reports the execution
to a dashboard already running on the default local URL, started
with ``python -m expect_observe_dashboard``. A run never starts
one. A URL names another dashboard. The dashboard is a
separate install, ``pip install "expect-observe[dashboard]"``.
Without the argument, or with ``False``, that package is not
imported. Several executions may
report to the same host. The page separates them by
``run_id``.

A machine runs a finite task by default, ending at a final state or
``Done``. With ``perpetual=True`` it needs no final state: it keeps
observing and acting, resting in a state with ``Stay`` or ``None`` when there is
nothing to do, until the caller asks it to stop. That is still a
single run, one long one. The guards that bound a finite run can each
be turned off explicitly with ``None``.
"""

from expect_observe.async_machine import AsyncMachine
from expect_observe.errors import (
    Anomaly,
    CallbackFailed,
    DashboardNotInstalled,
    DashboardUnreachable,
    MachineAlreadyRan,
    NoActiveRun,
    ResumeNotAllowed,
)
from expect_observe.machine import Machine
from expect_observe.runtime import Runtime, get_runtime
from expect_observe.state import AsyncState, State
from expect_observe.types import (
    Cycle,
    Detection,
    Done,
    Evidence,
    Expect,
    Finished,
    MachineSnapshot,
    Mode,
    NearMiss,
    Observation,
    ObservationKind,
    ObservedEvidence,
    Outcome,
    Paused,
    RunResult,
    StateName,
    StateSnapshot,
    Stay,
    TransitionSnapshot,
    UnknownState,
)

__all__ = [
    "Anomaly",
    "AsyncMachine",
    "AsyncState",
    "CallbackFailed",
    "Cycle",
    "DashboardNotInstalled",
    "DashboardUnreachable",
    "Detection",
    "Done",
    "Evidence",
    "Expect",
    "Finished",
    "Machine",
    "MachineAlreadyRan",
    "MachineSnapshot",
    "Mode",
    "NearMiss",
    "NoActiveRun",
    "Observation",
    "ObservationKind",
    "ObservedEvidence",
    "Outcome",
    "Paused",
    "ResumeNotAllowed",
    "RunResult",
    "Runtime",
    "State",
    "StateName",
    "StateSnapshot",
    "Stay",
    "TransitionSnapshot",
    "UnknownState",
    "__version__",
    "get_runtime",
]

__version__ = "0.7.0"
