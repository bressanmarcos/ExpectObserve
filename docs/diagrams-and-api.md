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
    label = "Signup form"
    checks = ("email field",)
    transitions = {"Success": "submitted"}

    def detect(self, world):
        return True


class Success(State):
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
| `name` | Exact class name | Unique state name. |
| `label` | Resolved state name | Diagram label. |
| `checks` | `()` | Labels of the conditions `detect()` tests. |
| `transitions` | `{}` | Target name to diagram label. `"*"` permits any valid destination; a named target beside it keeps its label. |
| `timeout` | `120.0` | Seconds in the state before a `timeout` anomaly. `None` off. |
| `final` | `False` | Observing the state ends the execution. No `act()` allowed. |
| `handoff` | `False` | Observing the state pauses the execution before any action. No `act()` allowed, and not combined with `final`. |
| `reobserve_before_act` | `None`, inherit | Run `detect()` again right before `act()`; abort when it no longer matches. `False` off for this state, `True` on even if the machine turned it off. |
| `priority` | `0` | Precedence when several states match. Only the ordering matters, negatives allowed, no value special. Highest wins the tie before history and expectation; crossing priority dispenses with declared edges in strict mode, equal priority does not. |

Each concrete subclass defaults `name` to its exact class name and
defaults `label` to the resolved name. An explicit `name` therefore
also becomes the default label; an explicit `label` overrides that
default. Names and labels must contain a non-whitespace character;
internal spaces are allowed.

## Machine

| Signature | Purpose |
| --- | --- |
| `Machine(name, states=[...], mode="lenient", store=None, max_acts_per_state=20, unknown_grace_cycles=3, reobserve_before_act=True, near_miss_max_missing=1, poll=3.0, max_cycles=1000, should_stop=None, sleep=time.sleep, dashboard=False)` | Build and validate. States may be empty and need not include a final state. `poll` is the pause between observations, `max_cycles` caps the whole execution across calls, `should_stop` is checked before each `act()`, `sleep` performs the pause. `dashboard=True` reports every call to the dashboard already running on the local default URL; a URL names another one. |
| `machine.run(world, ctx)` | Run the execution: start it, or continue it past a handoff pause or after `step()`. Returns `Finished` or `Paused`. |
| `machine.step(world, ctx, only_valid_states=True)` | Run the execution one step: finish what the last call left, then stop right before the next `act()`. Returns `None` between steps, or `Finished` or `Paused`. `only_valid_states=False` also stops at unknown observations and before an anomaly raises. |
| `machine.on_observe(callback, suppress=True)`, `on_cycle`, `on_unknown`, `on_anomaly`, `on_handoff` | Subscribe a callback to that event; returns the function that unsubscribes it. Subscribers stay across calls. With `suppress=False`, a raising subscriber stops the run with `CallbackFailed` after the others ran. |
| `machine.observe(world, last=None, expected=None, ctx=None)` | The observed state, uniqueness guard applied. Raises `Anomaly`. |
| `machine.matched(world, ctx=None)` | Every matching state name. Refreshes `machine.evidence`. |
| `machine.edges()` | Declared edges between real states, and dynamic observed edges. The wildcard is permission, not an edge. |
| `machine.snapshot()` | Declared shape as frozen serializable data: `MachineSnapshot` with states, declared transitions and labels, mode, and near-miss sensitivity. No state instance travels with it. |
| `machine.to_mermaid()`, `machine.to_dot()`, `machine.to_svg()` | Diagrams from the definition and the store. |
| `AsyncMachine(...)`, `await machine.run(...)`, `await machine.step(...)` | The async twin, built from `AsyncState` instances. |

`should_stop` is checked only after a confirmed observation, not on
unknown observations. An empty machine therefore cannot stop through
`should_stop`; unknown grace, the resulting anomaly, and `max_cycles`
still apply.

`Machine[W, C]` and `AsyncMachine[W, C]` are generic over the world
and context types, inferred from states declared as `State[W, C]` or
`AsyncState[W, C]`; `run`, `step`, `observe`, and `matched` take
those types. Unparametrized states leave both open.

Attributes: `name`, `mode`, `store`, `max_acts_per_state`,
`unknown_grace_cycles`, `reobserve_before_act`,
`near_miss_max_missing`, `poll`, `max_cycles`, `should_stop`,
`sleep`, `dashboard`, `states`, `observed`, `evidence`, `run_id`.
`run_id` is `None` until a watched call starts, then it stays for
every later call of the execution. `Mode` is `"lenient"` or
`"strict"`.

## Results and failures

- `Finished(state, unknown_episodes)`: the execution ended.
- `Paused(state, unknown_episodes)`: handoff pause.
- `UnknownState`: one transient unknown episode, declared to the
  `on_unknown` subscribers.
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
  the `on_observe` subscribers after the
  evidence is decided and before `act()` runs, every turn:
  `machine`, `cycle`, `candidates`, `evidence`, `expected`,
  `near_misses`, with `kind` and `observed` derived from the
  surviving candidates: empty is `"unknown"`, one is
  `"confirmed"`, several still tied is `"ambiguous"`. See
  [Evidence and context](evidence-and-context.md).
- `Cycle`: frozen record of one finished turn, handed to the
  `on_cycle` subscribers on every way out
  of a cycle: `machine`, `cycle`, `observed`, `matched`,
  `evidence`, `expected`, `outcome`, `detect_ms`,
  `detector_errors`, `act_ms`. Writing a journal from it belongs
  to the caller; without a subscriber nothing is timed or built.
  See [Evidence and context](evidence-and-context.md).
- `CallbackFailed`: ends the run when subscribers registered with
  `suppress=False` raised; its `__cause__` is an `ExceptionGroup`
  of their exceptions.
- `NoActiveRun`: `get_runtime()` called outside a run.
- `MachineAlreadyRan`: `run()` or `step()` after the execution
  ended.
- `DashboardNotInstalled`: `dashboard` was set and the extra is
  not installed. The run does not start. Install with
  `pip install "expect-observe[dashboard]"`.
- `DashboardUnreachable`: `dashboard` was set and no dashboard
  answered there. The run does not start; start one with
  `python -m expect_observe_dashboard`.
- `MachineSnapshot`, `StateSnapshot`, `TransitionSnapshot`: the
  declared shape as frozen serializable data from
  `machine.snapshot()`, for tests, diagrams, auditors, and
  watchers that consume the definition without knowing the
  machine. `json.dumps(asdict(snapshot))` serializes it as it
  stands; observed and dynamic transitions are not in it.
- `StateName`: a state's name, a plain alias for `str`.
- `Evidence`, `Detection`, `ObservedEvidence`: the evidence types,
  see [Evidence and context](evidence-and-context.md).
- `Outcome`: what `act()` returns, `Expect`, `Stay`, or `None`.
  `Expect` takes one or more destinations and combines with `|`;
  `Stay` is sugar for expecting the current state; `None` expects
  nothing. No outcome ends or pauses an execution; observing a
  `final` or `handoff` state does.

## Limits, honestly

- Detectors are yours to maintain. When the page changes, evidence
  stops matching and the machine says so. It does not heal itself.
- Observation is deterministic. No probability, belief state, or
  perception layer. A probabilistic estimator can feed a detector
  with a threshold as named evidence.
- One machine, one execution. Recreate through the builder. The store
  carries what earlier executions learned.
- Handoff declares the pause; its state name and label say what is
  missing. Channel, wait, and approval policy belong to the caller.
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
