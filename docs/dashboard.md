# Watch a machine run

The dashboard is a local web page that shows executions as they
run: the declared graph with the current state, the previous
state, and the last transition lit, dynamic edges derived from
the observed flow, and the current cycle with its evidence
grouped by state. Reporting observations as well as cycles
lights the current state before its action finishes, and shows
unknown and ambiguous turns as they happen, near misses and
tied candidates included, with no state invented for them.
Several machines can report to one server, from one process or
many.

It lives in its own distribution, `expect-observe-dashboard`, in
`packages/dashboard/` of the same repository, so installing the
core alone carries no page files and no vendored graph library.
The Python code is standard library only like the core. The page
is plain files with their own extensions, `assets/index.html`,
`assets/index.css`, and `assets/index.js`, served by the dashboard
server. Its graph uses
[Cytoscape.js](https://js.cytoscape.org/) 3.35.1, vendored as
`assets/cytoscape.min.js` with its MIT license beside it, so the
page works offline and loads nothing from a CDN. Install the
distribution itself, or the core extra that depends on it:

```bash
pip install expect-observe-dashboard
# or: pip install "expect-observe[dashboard]"
python -m expect_observe_dashboard
```

The server listens on `http://127.0.0.1:8765`. Localhost is the
default on purpose: state and check names come from the watched
application. `--host` and `--port` move it when you mean to.

## Report a machine

A reporter is an `on_cycle` callback, and its `on_observe`
method is the matching `on_observe` callback. Both only enqueue
and return; a separate thread posts batches, so a slow or missing
dashboard never takes time from the machine and never raises into
its run. A full queue drops the oldest event and counts the drop,
cycles and observations counted apart and shown on the page: a
lost observation only means the page lit the state at its cycle
instead of before the action.

The reporter never receives the machine. It receives the declared
shape as data, `machine.snapshot()`: a frozen, serializable
`MachineSnapshot` with states, declared transitions and labels,
priorities, final and handoff marks, and the near-miss
sensitivity, sent with the first batch so the page can draw
states and edges never visited. The core knows nothing of the
dashboard, and the dashboard knows no machine: observations, cycles, and a
snapshot are the whole coupling.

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
reporter = DashboardReporter(machine.snapshot(), server.url)
result = machine.run(
    {"stage": "form"},
    ctx={},
    poll=0,
    on_cycle=reporter,
    on_observe=reporter.on_observe,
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

`close()` flushes the last events and marks the execution ended,
bounded by a short timeout: a dead dashboard returns `False`
instead of holding the process. One reporter is one execution.
Reuse it across `resume()` stretches of the same job and the
execution stays whole, ordered by the reporter's own sequence
even though cycle numbers restart. A new job gets a new reporter.

On `AsyncMachine`, `AsyncDashboardReporter` is the twin: the async
callbacks enqueue and return, a separate task posts, and
`await reporter.close()` flushes. It takes the same snapshot or
bare URL, and wires up the same way:
`on_cycle=reporter, on_observe=reporter.on_observe`.

The snapshot is optional. `DashboardReporter(server.url)`, or no
argument for the default local server, reports events only: the
page then draws the states and moves observation actually
reached, expected edges from outcomes, every other observed move
dynamic, and near misses at the default sensitivity. What the
snapshot adds is exactly the declared half: unvisited states and
edges, labels, priorities, final and handoff marks, and the
configured near-miss sensitivity.

## What the page shows

- Executions, freshest first, active ones marked. An execution is
  active while batches arrive and ended when it closes or goes
  silent. Click one to watch it.
- The graph: declared, drawn from the snapshot the reporter sends
  with its first batch, states, labels, priorities, final and
  handoff marks, declared transitions with their labels; or
  observed only, derived from cycles when no snapshot was
  reported. Cytoscape.js lays it out with its directed
  `breadthfirst` layout, flow running left to right, the canvas
  sized to the graph and fitted to the whole graph with a margin
  instead of a fixed tall box. The current
  state is lit green, the previous state and the last
  transition taken are blue, final states carry a double
  border, and priority is written on every state. Refreshing the
  current cycle does not reset layout, pan, or zoom.
- Dynamic edges, derived on the server from consecutive observed
  states outside the declared transitions, the wildcard
  permission, and priority crossings, counted and dashed orange,
  the library rule.
- The current observation, marked by kind, with its evidence:
  a confirmed state while it acts, an unknown turn with its
  near misses, or an ambiguous turn with its tied candidates
  lit amber, none of them confirmed. Then the current cycle it
  reconciles into: observed state or unknown, candidates,
  expected destinations, outcome, and dropped cycles and
  observations. Evidence
  is grouped by state, each group holding its checks, its
  detector time, and its detector error when one raised. On an
  unknown cycle no state lights, and near misses name the states
  that failed by few checks, which is where the page earns its
  keep.

Executions and cycles are kept in memory, bounded, newest kept.
Nothing is persisted: restart the server and the page starts
empty. An observation is provisional: it shows the turn and
its evidence, and the cycle that follows in the reporter's event
order reconciles it, across `resume()` stretches where cycle
numbers restart. History, counts, dynamic edges, and the last
transition come from cycles alone. An unknown or ambiguous
observation confirms no state, so no state lights as current
for it: unknown shows its near misses, ambiguous lights every
tied candidate amber, and the last transition stays the last
move a cycle actually made.

Next: [Diagrams and API](diagrams-and-api.md).
