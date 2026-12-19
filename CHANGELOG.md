# Changelog

All notable changes to this project are documented here. The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

- **Breaking observer delivery contract:** every `on_*` registration now
  accepts `wait=False, suppress=True` as defaults. `wait=True` invokes the
  observer in the machine emission and provides backpressure; `wait=False`
  is fire-and-forget. Supported combinations are `wait=True` with
  `suppress=True` or `suppress=False`, and `wait=False` with
  `suppress=True` only. Invalid combinations raise
  `InvalidObserverOptions`.
- Synchronous fire-and-forget observers run in one daemon background
  worker thread, with a thread-safe, unbounded FIFO backlog. Cross-thread
  delivery is isolated and captured context is preserved. Waited observers
  run on the machine thread; use `wait=True` when delivery must complete
  before the machine continues or for backpressure. Fire-and-forget
  deliveries drain at the end of `run()` and `resume()`; unsubscribing
  does not cancel deliveries already scheduled.
- Asynchronous fire-and-forget observers are scheduled with `create_task`;
  each task is independent, and only fire-and-forget-to-fire-and-forget
  FIFO delivery is guaranteed. Waited async observers remain awaited
  sequentially in registration order. Terminal shutdown drains scheduled
  deliveries. Fire-and-forget `Exception`s are suppressed and recorded;
  `BaseException`s are retained and surfaced at drain in a
  `BaseExceptionGroup`, chained to any active run error.
- Migration: callbacks that depend on completed delivery, such as journal
  writers and snapshot consumers, must pass `wait=True`. The dashboard
  reporter is documented and intended to use `wait=True`.
- **Breaking:** the machine is now an observable. Multiple
  observers register directly on `Machine` or `AsyncMachine`
  through `on_observe`, `on_cycle`, `on_unknown`, `on_anomaly`,
  and `on_terminal`; every `on_*` callback parameter is removed
  from `run()` and `resume()`. `on_handoff` and inline handoff
  resolution are removed: handoff always returns `Paused`, and
  the caller supplies the next values and calls `resume()`.
  `on_terminal` receives `Finished` or `Paused`, and
  `ObserverError` replaces unsuppressed observer failures with
  an `ExceptionGroup` as its cause.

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
