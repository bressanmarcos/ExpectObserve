# Changelog

All notable changes to this project are documented here. The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.9.0]

- Breaking: `perpetual` is removed from `Machine`, `AsyncMachine`,
  machine properties, snapshots, and dashboard payloads. Machines
  may have no states or no final state without an opt-in. Empty
  machines observe unknown; existing unknown grace and cycle limits
  still apply. Observing a final state still ends the execution.

- State subclasses may omit `name` and `label`: an omitted name is
  the exact concrete class name, and an omitted label follows the
  resolved class-level name. Explicit class-level values still win.
  Breaking: names and labels must contain a non-whitespace
  character, so the previously accepted `label=""` is rejected.
  Resolved labels now appear in snapshots.

## [0.8.0]

- Breaking: `resume()` and `ResumeNotAllowed` are gone. `run()`
  starts the execution, and calling it again continues it past a
  handoff pause, with the same fresh budgets, clocks, and cycle
  numbering `resume()` gave. Once the execution ended, `run()`
  raises `MachineAlreadyRan`, whose message says how it ended.

- Breaking: `poll`, `max_cycles`, `should_stop`, `sleep`, and
  `dashboard` move from `run()` to the `Machine` and `AsyncMachine`
  constructors, which validate them, and are readable as
  attributes. `run(world, ctx)` takes nothing else. `max_cycles`
  now caps the whole execution: cycles before a handoff pause,
  after it, and across steps all count toward the same budget.

- `machine.step(world, ctx)`, on `Machine` and `AsyncMachine`,
  runs the execution step by step for debugging: each call
  finishes what the previous one left, then observes until a
  state is confirmed and stops right before its `act()`. It
  returns `None` between steps, and `Finished` or `Paused` as
  `run()` does. `only_valid_states=False` also stops at unknown
  observations and before an anomaly raises. `run()` continues a
  stepped execution, and either call continues a handoff pause.

- Breaking: only observation ends or pauses an execution. `Done`
  is gone: `act()` returns `Expect`, `Stay`, or `None`, and the
  default `act()` returns `None`. Observing a `handoff` state now
  pauses the execution before any action, the way observing a
  `final` state ends it. A `final` or `handoff` state that defines
  `act()`, or a state that is both, raises `ValueError` when the
  machine is built.

- Breaking: `need` is gone, from states and from `Paused`, which
  is now `Paused(state, unknown_episodes)`. The handoff state's
  name and `label` say what is missing.

  To migrate a handoff state whose `act()` returned `Done()` while
  an input was missing, split it in two: the handoff state, whose
  detector also checks that the input is missing in the context,
  for example `detect(self, page, ctx)`, and a sibling state that
  matches once the input is there and acts on it. Continuing the
  pause observes again and finds the sibling. To end an execution
  from `act()`, change the world so a final state matches and
  return `Expect` with it. See [Pause for a human](docs/handoff.md),
  which also covers pausing on a program decision.

- `Machine[W, C]` and `AsyncMachine[W, C]` are generic over the
  world and context types, inferred from states declared as
  `State[W, C]` or `AsyncState[W, C]`, so a type checker rejects
  `run()`, `step()`, `observe()`, or `matched()` called with the
  wrong world or context.

- Breaking: `machine.validate()` is gone. Construction validates
  the definition, and `run()`, `step()`, and `snapshot()` validate
  it again before using it, so a definition mutated by hand still
  raises `ValueError` there.

## [0.7.0]

- Breaking: machines are observable. `run()` and `resume()` no
  longer take `on_observe`, `on_cycle`, `on_unknown`,
  `on_anomaly`, or `on_handoff`. Subscribe on the machine instead,
  `machine.on_cycle(callback, suppress=True)` and its siblings,
  each returning the function that unsubscribes the callback.
  Subscribers stay across `run()` and `resume()`, are called in
  registration order, and several may listen to one event; a
  handoff is resolved when any `on_handoff` subscriber returns
  true.

- Breaking: a raising callback no longer ends the run by default.
  Its exception is logged on the `expect_observe` logger and the
  run goes on. Subscribe with `suppress=False` to stop the run
  instead: every subscriber of the event still runs, then the new
  `CallbackFailed`, raised from an `ExceptionGroup` of what the
  strict subscribers raised, ends it.

- Breaking: the machine never reads the context. A truthy
  `"stop"` or `"should_stop"` key, or attribute of that name, in
  `ctx` no longer ends the execution; pass `should_stop` to `run()`
  or `resume()`, which may read your context, for example
  `should_stop=lambda: ctx["done"]`.

- Breaking: on `AsyncMachine`, `on_anomaly` takes an async
  callback like the other events, and all subscribers of an event
  run concurrently with `asyncio.gather`.

- Breaking: `DashboardReporter` and `AsyncDashboardReporter` take
  the machine as their first argument instead of a snapshot. They
  take the snapshot and subscribe to `on_observe` and `on_cycle`
  themselves, and `close()` unsubscribes. They are no longer
  callbacks: `__call__`, `on_observe`, and `on_cycle` are removed,
  and a reporter without a machine is no longer possible.

- Breaking: `infer()` is removed from `Machine` and
  `AsyncMachine`. Call `observe()`, which it was an alias of.

- Breaking: `Cycle.candidates` is now `Cycle.matched`. It still
  lists every state whose detector matched, before any tie was
  broken. The old name read like `Observation.candidates`, which
  lists only the states that survived the tie.

- Breaking: `Machine.candidates()` and `AsyncMachine.candidates()`
  are now `matched()`, the same name as the `Cycle` field.

- Breaking: the `states`, `evidence`, and `observed` setters on
  `Machine` are removed. The properties stay read-only.

- Breaking: the `expect_observe.logger` attribute is removed.
  Unknown episodes without a callback still warn on the
  `expect_observe` logger: use `logging.getLogger("expect_observe")`.

- Breaking: `DashboardReporter.flush()` and
  `AsyncDashboardReporter.flush()` are removed. `close()` posts
  the last records.

- Breaking: the dashboard wire format names what it carries a
  record. Batches post to `/api/runs/{run_id}/records` with a
  `records` list of `{"seq": ..., "record": ...}` envelopes, the
  run detail has `records` and the summary `record_count`, and
  `DashboardStore` takes `max_records_per_run`. A reporter and a
  server must be on the same version.

- Breaking: dashboard run summaries no longer carry `started_at`,
  and an observation record no longer carries `kind`. A finished
  record now carries both `matched` and the observation's
  `candidates`, so an ambiguous turn lights only the tied states.

- Breaking: `expect_observe_dashboard.watch.DashboardJob` is now
  `DashboardExecution`, and the docs say "execution" for the whole
  work a machine does across handoff pauses.

- Breaking: `run()` and `resume()` never start a dashboard. They
  report to one already running, started with
  `python -m expect_observe_dashboard` or `DashboardServer`.
  `dashboard` takes `True`, `False`, or a URL: `True` reports to
  `http://127.0.0.1:8765`, and a URL as given. Ports are no longer
  accepted, and nothing is printed. The run asks the target's `/healthz`
  first and raises the new `DashboardUnreachable` without starting
  when no dashboard answers. `/healthz` now also reports
  `"service": "expect-observe-dashboard"`. `DashboardPortInUse` is
  removed.

- The repository is a workspace of two folders,
  `packages/expect-observe` and `packages/expect-observe-dashboard`,
  each with its own `pyproject.toml`, `README.md`, `LICENSE`, and
  `src/`. The root `pyproject.toml` holds only the workspace, the
  dev group, and tool settings. Installed packages are unchanged.

## [0.6.0]

- `dashboard` on `run()` and `resume()`, for `Machine` and
  `AsyncMachine`. `True` starts a local dashboard on the default
  port, prints the URL once, and does not open a browser. If that
  port is taken, `DashboardPortInUse` is raised and the run does
  not start. `0`, or a URL whose port is `0`, takes any free port.
  A URL reports to a dashboard that is already running. Several
  executions can share it, and the server separates them by
  `run_id`. Omitted or `False`, watching stays off and the
  dashboard package is not imported. The extra is a separate
  install, `pip install "expect-observe[dashboard]"`; if it is
  missing, `DashboardNotInstalled` is raised and the run does not
  start. The snapshot is sent automatically. Caller `on_observe`
  and `on_cycle` callbacks still run: both are called, and the
  first exception is raised again. `run_id` is generated on the
  first watched call, stored on the machine, and reused by
  `resume()`. Each call builds its own reporter and closes it
  when the call ends, including an anomaly, after a short flush.
  The shared dashboard stays up.
- `machine.snapshot()`: the declared shape as a frozen,
  serializable `MachineSnapshot` of `StateSnapshot` and
  `TransitionSnapshot` values, states with name, label, checks,
  priority, final, and handoff, declared transitions with labels
  and wildcard permission as a `"*"` target, plus mode, perpetual
  flag, and near-miss sensitivity. No state instance travels with
  it, so consumers of the definition never know the machine.
- Dashboard in its own distribution, `expect-observe-dashboard`
  with its code in `src/expect_observe_dashboard/` beside the
  core package, so the core wheel carries no page files or
  vendored graph library. The
  `dashboard` extra is a real dependency on it, versions move
  together, and one release tag publishes both. Its Python code
  is standard library only like the core.
  `python -m expect_observe_dashboard` serves a
  local page listing executions, drawing the declared graph with
  the current state, the previous state, and the last transition
  lit, deriving dynamic edges from the observed flow, and
  showing the current state with its evidence grouped by state.
  `DashboardReporter` and `AsyncDashboardReporter` receive a
  `MachineSnapshot` from `machine.snapshot()`. The server address
  is the `url` argument. An omitted snapshot draws the observed
  graph only. The machine itself is never accepted.
  Pass the reporter as `on_observe` and `on_cycle`: the
  observation is enqueued as soon as the state is decided,
  before `act()` runs, and the finished cycle replaces that
  same turn with outcome, detector times, and errors. A separate
  thread or task posts batches, a full queue drops the oldest
  record and counts it, and a slow or missing dashboard never
  takes time from the watched machine or raises into its run.
  Executions live in bounded server memory. The page ships as
  files with their own extensions, `assets/index.html`,
  `assets/index.css`, and `assets/index.js`, in the dashboard
  wheel and sdist. The graph uses Cytoscape.js 3.35.1, vendored
  with its MIT license for offline use and no CDN.

## [0.5.0]

- `on_observe` on `run()` and `resume()`: every observation
  reports one frozen `Observation` with the surviving
  candidates, evidence, expectation, and near misses, after the
  evidence is decided and before `act()` runs, so a watcher
  shows the current state, or the lack of one, without waiting
  for the cycle to finish. Empty candidates is an unknown turn,
  one is the confirmed state, and several still tied is
  ambiguous; `kind` and `observed` are derived from the
  candidates, never stored beside them. Without a callback
  nothing is copied or built, and a callback that raises ends
  the run before the action, like `on_cycle`.

## [0.4.0]

- Near misses on observation anomalies: `unknown` and
  `ambiguous` carry `Anomaly.near_misses`, frozen `NearMiss`
  values naming each state that held at least one check and
  failed at most `near_miss_max_missing` (new machine argument,
  default 1, zero off), with the labels that did not hold,
  fewest missing first. A plain boolean detector is never near,
  and other anomaly kinds carry an empty tuple.

## [0.3.0]

- `on_cycle` on `run()` and `resume()`: every turn of the loop
  reports one frozen `Cycle` with the observed state, candidates,
  evidence, expectation, outcome, detector times and error type
  names, and action time, on unknown, aborted, final, paused, and
  anomaly turns alike. Writing a journal from it belongs to the
  caller; without a callback nothing is timed or built, and a
  callback that raises ends the run.
- `StateName`, a plain alias for `str`, wherever a string names a
  state: `Cycle` fields, evidence and detector mappings keyed by
  state name, `Expect` targets, transitions, edges, `Runtime`,
  results, and related signatures. Labels, messages, outcomes,
  and machine names stay `str`.

## [0.2.0]

- `priority` on a state: only the ordering matters, negatives
  allowed and no value special. The highest priority wins the tie
  before history and expectation, crossing priority dispenses
  with declared edges in strict mode while equal priority does
  not, and states above the lowest priority draw as dashed side
  nodes in diagrams.

## [0.1.0]

First public release.

- `get_runtime()`: a frozen snapshot of the running cycle that a
  state can read inside `detect()` and `act()`.
- Wildcard transitions: `transitions = {"*": "close"}` declares
  generic permission to reach any valid state in strict mode, while
  `Expect` keeps naming the intended destination.

- State machines that follow the observed state: every state confirms
  itself from evidence before the machine trusts it.
- `Expect`, `Stay`, and `Done` outcomes, with divergence raised as a
  named `Anomaly` instead of a silent guess.
- Named evidence through `Evidence`, `Detection`, and
  `ObservedEvidence`.
- Handoff states with `Paused`, `resume()`, and `on_handoff`.
- Transient unknown grace with `on_unknown` episodes.
- Perpetual machines and an async twin over a shared decision core.
- Diagrams generated from the code: Mermaid, DOT, and SVG.
- Tutorial documentation with runnable examples, including browser
  automation with Playwright or Selenium.
