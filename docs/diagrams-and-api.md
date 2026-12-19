# Diagrams and API

## Diagrams from the code

Declared transitions draw the diagram. Observed dynamic transitions
and unknown episodes from the store draw dashed. A `"*"` wildcard
transition, generic permission to reach any valid state, draws once
as a dashed edge to an "any state" node, never as an edge to every
state it permits; a named transition beside it keeps its own edge
and label. Priority is only an ordering: states above the lowest
priority present draw as dashed side nodes with every priority
named, never with an edge to every state they can interrupt.

```python
from expect_observe import Machine, State


class Form(State):
    name = "form"
    label = "Signup form"
    checks = ("email field",)
    transitions = {"success": "submitted"}

    def detect(self, world):
        return True


class Success(State):
    name = "success"
    final = True

    def detect(self, world):
        return False


machine = Machine("signup", states=[Form(), Success()])
print(machine.to_mermaid())
print(machine.to_dot())
print(machine.to_svg().startswith("<svg"))
```

- `to_mermaid()`: renders on GitHub, paste it in a README or issue.
- `to_dot()`: Graphviz.
- `to_svg()`: deterministic SVG, no external dependency.

`label` names the node, `checks` lists what `detect()` tests, and
each `transitions` value labels its edge.

## State attributes

| Attribute | Default | Meaning |
| --- | --- | --- |
| `name` | `""`, rejected | Unique state name, explicit. |
| `label` | `""` | Diagram label. Empty shows the name. |
| `checks` | `()` | Labels of the conditions `detect()` tests. |
| `transitions` | `{}` | Target name to diagram label. `"*"` permits any valid destination; a named target beside it keeps its label. |
| `timeout` | `120.0` | Seconds in the state before a `timeout` anomaly. `None` off. |
| `final` | `False` | Reaching the state ends the job. |
| `handoff` | `False` | `Done()` here pauses instead of ending. |
| `need` | `""`, required if `handoff` | What the caller must supply. |
| `reobserve_before_act` | `None`, inherit | Run `detect()` again right before `act()`; abort when it no longer matches. `False` off for this state, `True` on even if the machine turned it off. |
| `priority` | `0` | Precedence when several states match. Only the ordering matters, negatives allowed, no value special. Highest wins the tie before history and expectation; crossing priority dispenses with declared edges in strict mode, equal priority does not. |

## Machine

| Signature | Purpose |
| --- | --- |
| `Machine(name, states=[...], mode="lenient", store=None, max_acts_per_state=20, perpetual=False, unknown_grace_cycles=3, reobserve_before_act=True, near_miss_max_missing=1)` | Build and validate. |
| `machine.run(world, ctx, poll=3.0, max_cycles=1000, should_stop=None, sleep=time.sleep, dashboard=None)` | Run one job. Returns `Finished` or `Paused`. `dashboard=True` watches it on the local page. |
| `machine.resume(world, ctx, ...)` | Continue a handoff pause. Same arguments as `run()`. |
| `machine.on_observe(observer, *, wait=False, suppress=True)`, `on_cycle(...)`, `on_unknown(...)`, `on_anomaly(...)`, `on_terminal(...)` | Register persistent observers. Each returns an idempotent unsubscribe callable. |
| `machine.observe(world, last=None, expected=None, ctx=None)` | The observed state, uniqueness guard applied. Raises `Anomaly`. |
| `machine.candidates(world, ctx=None)` | Every matching state name. Refreshes `machine.evidence`. |
| `machine.edges()` | Declared edges between real states, and dynamic observed edges. The wildcard is permission, not an edge. |
| `machine.snapshot()` | Declared shape as frozen serializable data: `MachineSnapshot` with states, declared transitions and labels, mode, perpetual flag, and near-miss sensitivity. No state instance travels with it. |
| `machine.to_mermaid()`, `machine.to_dot()`, `machine.to_svg()` | Diagrams from the definition and the store. |
| `AsyncMachine(...)`, `await machine.run(...)`, `await machine.resume(...)` | The async twin, built from `AsyncState` instances. |

Attributes: `name`, `mode`, `store`, `max_acts_per_state`,
`perpetual`, `unknown_grace_cycles`, `reobserve_before_act`,
`near_miss_max_missing`, `states`, `observed`, `evidence`,
`run_id`, `suppressed_observer_errors`. The latter contains suppressed
observer `Exception`s in delivery order. `run_id` is `None` until a
call passes `dashboard`, then it stays for the job, including
`resume()`. `Mode` is `"lenient"` or `"strict"`.

## Observer contract

- Each topic accepts any number of observers, called in registration
  order. Registering the same callable twice creates two registrations.
  Each registration returns an idempotent unsubscribe callable; it
  removes only that registration. Registrations persist across
  `run()` and `resume()` until unsubscribed.
- Emission uses a snapshot: subscribing or unsubscribing during an
  emission affects later emissions, not the one in progress.
  Registration requires a callable observer and boolean `wait` and
  `suppress` options. The defaults are `wait=False, suppress=True`.
  Valid modes are:
  - `wait=True, suppress=True`: the observer is invoked and awaited
    (or awaited for async machines), but its `Exception`s are reported
    through the machine's suppressed-error channel.
  - `wait=True, suppress=False`: the observer is invoked and awaited,
    and failures are collected across the emission and raised as
    `ObserverError`.
  - `wait=False, suppress=True`: the observer is delivered
    fire-and-forget. This is the default.
- `wait=False, suppress=False` is invalid and raises
  `InvalidObserverOptions`. Invalid option types or that combination
  are options errors, not `TypeError`.
- Waited exceptions are not lost: with `suppress=True`, all waited
  observers of the topic still run and suppressed failures are recorded.
  With `suppress=False`, failures are collected across the emission
  and raised as `ObserverError`, caused by an `ExceptionGroup` in
  registration order, even for a single failure. A waited observer's
  `BaseException`, including cancellation, propagates immediately.
- A fire-and-forget observer's `Exception` is suppressed and recorded.
  A fire-and-forget `BaseException` is retained and raised as a
  `BaseExceptionGroup` during the end-of-run drain. If the run is already
  raising, its original exception remains primary and the observer failure
  is chained as its cause.
- On `Machine`, `wait=False` uses one background daemon worker thread
  and a thread-safe, unbounded FIFO backlog. Delivery is isolated from
  the machine thread and captured context variables are preserved.
  `wait=True` uses the machine thread and provides backpressure for
  slow or stateful consumers. Unsubscribing only removes future
  registrations: it does not cancel deliveries already scheduled.
  Terminal paths drain the worker backlog; terminal delivery then joins
  the already scheduled background work before the terminal call returns.
- On `AsyncMachine`, `wait=False` schedules an independent
  `create_task` delivery. FIFO is guaranteed only for
  fire-and-forget-to-fire-and-forget delivery; it is not a global
  ordering guarantee across mixed waited and FF observers.
  `wait=True` is awaited sequentially in registration order.
  Terminal paths drain scheduled deliveries.
- `on_terminal` receives `Finished` or `Paused` after the last
  cycle, when a `run()` or `resume()` stretch would return a result;
  stretches ending in an earlier error emit no terminal event.
  Observer return values are ignored. If an unsuppressed terminal
  observer fails, the result is not returned, but job state is
  already recorded: a paused job can still be resumed, and a
  finished job remains finished.
- `AsyncMachine` registration methods are synchronous, but their
  observers are async callables, awaited sequentially in registration
  order. `Machine` observers are plain callables.

## Results and failures

- `Finished(state, unknown_episodes)`: the job ended.
- `Paused(state, need, unknown_episodes)`: handoff pause.
- `UnknownState`: one transient unknown episode, delivered through
  `machine.on_unknown(observer)`.
- `Anomaly` with `kind` in `unknown`, `ambiguous`, `undeclared`,
  `timeout`, `act_budget`, `max_cycles`, plus `detail` and
  `near_misses`.
- `NearMiss(state, missing)`: a state that almost matched an
  observation, named on `unknown` and `ambiguous` anomalies when
  at least one check held and at most `near_miss_max_missing`
  failed. See [When nothing matches](unknown-and-guards.md).
- `Runtime`: frozen snapshot of the running cycle, read inside
  `detect()` and `act()` through `get_runtime()`: `state`,
  `previous`, `expected`, `cycle`, `acts_in_state`,
  `seconds_in_state`. See
  [Evidence and context](evidence-and-context.md).
- `Observation`: frozen record of one observation, handed to
  the `on_observe` observer after the
  evidence is decided and before `act()` runs, every turn:
  `machine`, `cycle`, `candidates`, `evidence`, `expected`,
  `near_misses`, with `kind` and `observed` derived from the
  surviving candidates: empty is `"unknown"`, one is
  `"confirmed"`, several still tied is `"ambiguous"`. See
  [Evidence and context](evidence-and-context.md).
- `Cycle`: frozen record of one finished turn, handed to the
  `on_cycle` observer on every way out
  of a cycle: `machine`, `cycle`, `observed`, `candidates`,
  `evidence`, `expected`, `outcome`, `detect_ms`,
  `detector_errors`, `act_ms`. Writing a journal from it belongs
  to the caller; without observation or cycle observers nothing is
  timed or built.
  See [Evidence and context](evidence-and-context.md).
- `NoActiveRun`: `get_runtime()` called outside a run.
- `MachineAlreadyRan`: second `run()` on one machine.
- `ResumeNotAllowed`: `resume()` without a handoff pause.
- `ObserverError`: unsuppressed observer failures from one topic
  emission. Its cause is an `ExceptionGroup` in registration order.
- `InvalidObserverOptions`: observer wait/suppression options are not
  boolean or request the invalid `wait=False, suppress=False` mode.
- `DashboardNotInstalled`: `dashboard` was set and the extra is
  not installed. The run does not start. Install with
  `pip install "expect-observe[dashboard]"`.
- `DashboardPortInUse`: `dashboard` asked for a local port that
  is already taken. The run does not start. The default port is
  not replaced with another one. Pass `0`, or a URL whose port
  is `0`, to take any free port.
- `MachineSnapshot`, `StateSnapshot`, `TransitionSnapshot`: the
  declared shape as frozen serializable data from
  `machine.snapshot()`, for tests, diagrams, auditors, and
  watchers that consume the definition without knowing the
  machine. `json.dumps(asdict(snapshot))` serializes it as it
  stands; observed and dynamic transitions are not in it.
- `StateName`: a state's name, a plain alias for `str`.
- `Evidence`, `Detection`, `ObservedEvidence`: the evidence types,
  see [Evidence and context](evidence-and-context.md).
- `Outcome`: what `act()` returns, `Expect`, `Stay`, `Done`, or
  `None`. `Expect` takes one or more destinations and combines with
  `|`; `Stay` is sugar for expecting the current state; `None`
  expects nothing.

## Limits, honestly

- Detectors are yours to maintain. When the page changes, evidence
  stops matching and the machine says so. It does not heal itself.
- Observation is deterministic. No probability, belief state, or
  perception layer. A probabilistic estimator can feed a detector
  with a threshold as named evidence.
- One machine, one job. Recreate through the builder. The store
  carries what earlier jobs learned.
- Handoff declares pause and need. Channel, wait, and approval
  policy belong to the caller.
- Unknown grace tolerates an unmodeled instant and delays real
  failure detection by the same window. Choose the number on purpose.
- Sync and async states never mix. Pick the loop your world has.

## Inspirations

- Moore and Mealy machines: a detector reading only the world, or
  the world with the run context.
- Harel's statecharts: declared transitions and guards.
- XState's model-based testing: expected state and observed state
  as different things, here compared at runtime instead of only in
  tests.
- CoMA, runtime conformance monitoring by Arcaini, Gargantini, and
  Riccobene: a monitor comparing the observed state of a running
  system with the expected state from a formal specification.
- Observability and state estimation for partially observed
  automata: when the current state can be uniquely determined from
  inputs and outputs, and what it means when it cannot.
- Mermaid and DOT: the diagram formats generated from the machine
  definition.
