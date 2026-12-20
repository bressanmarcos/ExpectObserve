# Watch a machine run

The dashboard is a local web page that shows executions as they
report: the declared graph with the current state, the
previous state, and the last transition lit, dynamic edges
derived from the observed flow, a timeline of reported turns,
and the selected turn with its evidence grouped by state.
Several machines can report to one server, from one process or
many.

It lives in its own distribution, `expect-observe-dashboard`.
`pip install expect-observe` does not include it, so the core
install carries no page files and no vendored graph library.
Install the extra, or install the dashboard package itself.
Both commands install the same distribution:

```bash
pip install "expect-observe[dashboard]"
pip install expect-observe-dashboard
```

The Python code is standard library only like the core. The page
is plain files with their own extensions, `assets/index.html`,
`assets/index.css`, and `assets/index.js`, served by the dashboard
server. Its graph uses
[Cytoscape.js](https://js.cytoscape.org/) 3.35.1, vendored as
`assets/cytoscape.min.js` with its MIT license beside it, so the
page works offline and loads nothing from a CDN.

## Watch from run()

Start the dashboard, then pass `dashboard` to `run()` or
`resume()`. A run never starts a dashboard. It reports to one that
is already running:

```bash
python -m expect_observe_dashboard
```

That command listens on `http://127.0.0.1:8765`, where
`dashboard=True` reports. A URL reports to a dashboard listening
there. `dashboard` is `True`, `False`, or a URL. The run asks the target's `/healthz` first: when no dashboard answers,
or something else answers, it raises `DashboardUnreachable` and
does not start, and a handoff pause stays intact for `resume()`.
A dashboard that stops mid-run only loses the later records.
Localhost is the
default on purpose: state and check names come from the watched
application. `--host` and `--port` move it when you mean to.
Several runs, in one process or many, can pass that same URL.
The server separates them by `run_id`.

Leave `dashboard` out, or pass `False`, and watching stays off.
The core does not import the dashboard package, and a run with
the argument missing pays nothing for it. If the extra is not
installed, `DashboardNotInstalled` names the install command and
the run does not start.

The declared snapshot is sent automatically. `on_observe` and
`on_cycle`, when you pass them, still run: yours is called, then
the dashboard, and if either raises the other still runs. The
first exception is raised again. `run_id` is generated the first
time watching is on and stored on the machine. `resume()` reuses
it, so a handoff and its continuation are one execution on the
page. Each call builds its own reporter and closes that reporter
when the call ends, including when the call raises, after a short
flush. The dashboard keeps running.

The example starts its own server on a free port, the way a test
would, and reports to it by URL:

```python
from expect_observe import Expect, Machine, State
from expect_observe_dashboard import DashboardServer


class Form(State):
    name = "form"
    transitions = {"sent": "submit"}

    def detect(self, world):
        return world["stage"] == "form"

    def act(self, world, ctx):
        world["stage"] = "sent"
        return Expect("sent")


class Sent(State):
    name = "sent"
    final = True

    def detect(self, world):
        return world["stage"] == "sent"


with DashboardServer(port=0) as server:
    machine = Machine("demo", states=[Form(), Sent()])
    result = machine.run({"stage": "form"}, ctx={}, poll=0, dashboard=server.url)
print(result.state)
```

## Owning the reporter

A reporter is an `on_observe` and `on_cycle` callback. It only
enqueues and returns. `on_observe` runs after the state is decided
and before `act()`, so the page can light that state while the
cycle is still open. `on_cycle` then replaces the same turn with
the finished cycle: outcome, detector times, and errors. A
separate thread posts batches, so a slow or missing dashboard
never takes time from the machine and never raises into its run.
A full queue drops the oldest record and counts the drop in
`reporter.dropped` and in the execution's `dropped` field on
`/api/runs`. The page does not show it. `dashboard=` on `run()`
builds this reporter for you. Use it yourself when you want to own the queue.

The reporter never receives the machine. It receives the declared
shape as data, `machine.snapshot()`: a frozen, serializable
`MachineSnapshot` with states, declared transitions and labels,
priorities, final and handoff marks, and the near-miss
sensitivity, sent with the first batch so the page can draw
states and edges never visited. The dashboard package knows no
machine. Callback values and a snapshot are the whole coupling, and
`run(dashboard=...)` is what takes the snapshot and passes it in.

```python
import json
import urllib.request

from expect_observe import Expect, Machine, State
from expect_observe_dashboard import DashboardReporter, DashboardServer


class Form(State):
    name = "form"
    transitions = {"sent": "submit"}

    def detect(self, world):
        return {"form shown": world["stage"] == "form"}

    def act(self, world, ctx):
        world["stage"] = "sent"
        return Expect("sent")


class Sent(State):
    name = "sent"
    final = True

    def detect(self, world):
        return world["stage"] == "sent"


server = DashboardServer(port=0).start()
machine = Machine("demo", states=[Form(), Sent()])
reporter = DashboardReporter(machine.snapshot(), url=server.url)
result = machine.run(
    {"stage": "form"},
    ctx={},
    poll=0,
    on_observe=reporter,
    on_cycle=reporter,
)
reporter.close()
with urllib.request.urlopen(f"{server.url}/api/runs") as response:
    runs = json.loads(response.read())["runs"]
print(result.state, runs[0]["machine"], runs[0]["last_observed"])
server.stop()
```

`DashboardServer` embedded in the application is the same server
the command runs, for opening the page from an execution. Port `0`
picks a free port and `server.url` reports it.

`close()` posts the last records and marks the execution ended,
bounded by a short timeout: a dead dashboard returns `False`
instead of holding the process. There is no separate flush.
One reporter reports one execution. Pass it to `run()` and every
`resume()` of that execution, then close it after the last call,
and the execution stays whole, ordered by the reporter's own
sequence even though cycle numbers restart. A closed reporter
does not reopen. To report a later stretch from a new reporter,
pass the old one's `run_id` and `seq` to it. `dashboard=` does
exactly that: it closes its reporter at the end of each call, and
the reporter `resume()` creates continues the same `run_id` after
the last sequence, so the page still shows one execution. Another
execution, from a fresh machine, gets a new reporter.

On `AsyncMachine`, `AsyncDashboardReporter` is the twin: the async
callbacks enqueue and return, a separate task posts, and
`await reporter.close()` posts the rest. It takes the same snapshot and
the same `url`, and the same `on_observe` plus `on_cycle` pair.

The snapshot is optional. `DashboardReporter(url=server.url)`, or no
argument for the default local server, reports observations and
cycles only: the
page then draws the states and moves observation actually
reached, expected edges from outcomes, and every other observed
move dynamic. What the snapshot adds is the declared half:
unvisited states and edges, labels, and final and handoff marks.
Priorities and the near-miss sensitivity travel in the snapshot,
and the page does not draw them.

## What the page shows

- Executions, freshest first, active ones marked. The list shows
  the last observed state, or `ambiguous` and `unknown` when that
  observation confirmed none. An execution is active while
  batches arrive and ended when it closes or goes silent. A cycle
  still open after `on_observe` stays active until that cycle
  finishes, even when `act()` takes longer than the silence window.
  Click one to watch it. A reload keeps the last execution
  selected while that execution is still on the page.
- The graph: declared, drawn from the snapshot the reporter sends
  with its first batch, states, labels, final and handoff marks, declared transitions with their labels; or
  observed only, derived from observations when no snapshot was
  reported. The page places states in columns by depth, left to
  right, so the first view has separated nodes and edges. A graph
  that would not fit at a readable size wraps onto the next row.
  Small graphs stay at their designed size. The frame opens at the
  height of the diagram, with a margin around the nodes. The
  diagram is fitted and centered on the first paint, and again
  when the selected execution changes or when states or edges are
  added or removed. If the graph still does not fit, the page
  keeps a readable zoom and centers the current state; drag the
  canvas to see the rest. A zoom or pan you set stays across
  later observations that do not change that shape. Nodes can be
  dragged, and a moved node stays where you leave it until the
  graph itself changes. The bottom edge of the graph resizes its
  height, and that height stays until you change it. The legend
  names each mark. A plain
  state keeps a solid border. The current state is green, the
  previous state is blue, and both take a light fill of that
  color. A final state keeps a double border, including when it
  is current or previous. A handoff state keeps a dashed border.
  A declared transition is a thin solid edge. The last transition
  taken is a thicker blue edge. A dynamic last transition stays
  dashed orange and thicker. Final and handoff are written
  under the state name. A confirmed state name is green, unknown
  is red, and ambiguous is violet, on Observations, the execution
  list, and the observed readout. On an ambiguous cycle the tied
  states are violet on the graph. Unknown and ambiguous light no
  current state. Edge labels wrap so long transition text stays
  readable.
- Dynamic edges, derived on the server from the last confirmed
  state and the next confirmed state, including across an unknown
  gap when the sequence is contiguous. A dropped record breaks
  that chain. The move is dynamic when it is outside the declared
  transitions, the wildcard permission, and priority crossings,
  counted and dashed orange, the library rule.
- Observations for the selected execution, one chip per reported
  turn. The same state can appear more than once. The page follows
  the latest observation by default. Click an earlier entry
  to inspect that observation, then use Follow latest to resume
  live watching.
  Hovering a check card or a graph balloon lightly marks that
  state on Checks by state, the graph, and every matching
  observation. Hovering one observation chip marks only that chip,
  plus the matching check and graph state. An ambiguous
  observation marks the tied states.
- The selected state as a short readout: observed state or
  unknown, expected destinations, outcome, and cycle number.
  Checks by state sit under that readout, with detector time and
  any detector error. A detector that raised still gets its card,
  even when it left no evidence. The observed state lists every check. Other
  states list only the checks that missed, and a state that held
  every check stays off the list. On an ambiguous cycle the tied
  state cards use the same violet as the ambiguous label. On an
  unknown cycle no state lights and every state keeps its checks,
  which is where the page earns its keep.

Executions and their records are kept in memory, bounded, newest
kept: `DashboardStore(max_runs=..., max_records_per_run=...)`.
Nothing is persisted: restart the server and the page starts
empty. With `on_observe`, the page can show the decided state
before `act()` finishes. The finished cycle then fills the
outcome. Passing only `on_cycle` still works, and then the page
lags the machine by at most one cycle.

A longer run with overlapping states, unknown cycles, and an
ambiguous stop is [desk_limits.py](../examples/desk_limits.py).

Next: [Diagrams and API](diagrams-and-api.md).
