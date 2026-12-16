# ExpectObserve dashboard

Watch [ExpectObserve](https://github.com/bressanmarcos/ExpectObserve)
machines run, from a local web page: executions reporting
observations and cycles, the declared graph laid out left to
right with the current state, the previous state, and the last
transition lit, dynamic edges derived from the observed flow,
and the current cycle with its evidence grouped by state. An
observation lights the current state, marked observed, before
its action finishes, and unknown and ambiguous turns show as
they happen, near misses and tied candidates included, with no
state invented for them; its cycle reconciles it.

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

```bash
python -m expect_observe_dashboard
```

The server listens on `http://127.0.0.1:8765`. Report a machine
with callbacks that only enqueue, so a slow or missing dashboard
never takes time from the machine:

```python
from expect_observe_dashboard import DashboardReporter

reporter = DashboardReporter(machine.snapshot())
machine.run(world, ctx, on_cycle=reporter, on_observe=reporter.on_observe)
reporter.close()
```

The full guide lives in the repository:
[docs/dashboard.md](https://github.com/bressanmarcos/ExpectObserve/blob/main/docs/dashboard.md).

## License

MIT, see [LICENSE](LICENSE). The page vendors
[Cytoscape.js](https://js.cytoscape.org/) 3.35.1 for graph layout,
under its MIT license, included beside the vendored file in
`src/expect_observe_dashboard/assets/`.
