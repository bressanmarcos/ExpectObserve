# ExpectObserve dashboard

Watch [ExpectObserve](https://github.com/bressanmarcos/ExpectObserve)
machines run, from a local web page: executions reporting cycles,
the declared graph laid out left to right with the current
state, the previous state, and the last transition lit, dynamic
edges derived from the observed flow, a history of observations,
and the selected observation with its evidence grouped by state.

This distribution is separate from the core on purpose. The core
stays small and dependency-free; the dashboard carries the page
files and a vendored Cytoscape.js for offline graph layout, and
only people who watch machines install it.

## Install

```bash
pip install expect-observe-dashboard
```

Or through the core extra, which resolves to this distribution:

```bash
pip install "expect-observe[dashboard]"
```

Distribution: `expect-observe-dashboard`. Import package:
`expect_observe_dashboard`.

## Run

The usual way is the `dashboard` argument of `run()` and
`resume()`. The dashboard is not in the core install. After the
extra above is installed:

```python
from expect_observe import Machine, State


class Ready(State):
    name = "ready"
    final = True

    def detect(self, world):
        return world["ready"]


machine = Machine("example", states=[Ready()])
machine.run({"ready": True}, {}, dashboard=0, poll=0)
```

`True` starts a local page on `http://127.0.0.1:8765`, prints
that URL once, and does not open a browser. If that port is
taken, the run fails instead of picking another port. `0` takes
any free port. A URL reports to a dashboard already running.
Several runs can share one page. They are separated by `run_id`.

You can also start the server yourself and own the reporter:

```bash
python -m expect_observe_dashboard
```

The server listens on `http://127.0.0.1:8765`. Register the
reporter's methods with the machine. The observation is enqueued as
soon as the state is decided, before `act()` runs, and the finished
cycle replaces that same turn. This self-contained example starts
its own server on a free port:

```python
from expect_observe import Machine, State
from expect_observe_dashboard import DashboardReporter, DashboardServer


class Ready(State):
    name = "ready"
    final = True

    def detect(self, world):
        return world["ready"]


server = DashboardServer(port=0).start()
machine = Machine("example", states=[Ready()])
reporter = DashboardReporter(machine.snapshot(), url=server.url)
machine.on_observe(reporter.on_observe, wait=True)
machine.on_cycle(reporter.on_cycle, wait=True)
machine.run({"ready": True}, {}, poll=0)
reporter.close()
server.stop()
```

The full guide lives in the repository:
[docs/dashboard.md](https://github.com/bressanmarcos/ExpectObserve/blob/main/docs/dashboard.md).

## License

MIT, see [LICENSE](LICENSE). The page vendors
[Cytoscape.js](https://js.cytoscape.org/) 3.35.1 for graph layout,
under its MIT license, included beside the vendored file in
`expect_observe_dashboard/assets/`.
