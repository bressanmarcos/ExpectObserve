"""Watch ExpectObserve machines run, from a local web page.

The core library stays dependency-free. It imports this package
only when ``run()`` or ``resume()`` is called with ``dashboard``
set, and this package knows no machine. A reporter consumes
the ``on_observe`` and ``on_cycle`` callbacks, enqueues each
observation as soon as the state is decided and replaces that
turn when the cycle finishes, and posts batches from a separate
thread or task, so watching never takes time from the watched
machine. The declared shape travels as data, a
``MachineSnapshot`` from ``machine.snapshot()``, never as the
machine itself; without one, the page draws only what
observation reaches. The server keeps executions in memory,
derives dynamic edges from the observed flow, and serves one
page: execution list, graph with the latest observed state lit,
and the current state with its evidence.

The usual way is the ``dashboard`` argument of ``run()`` and
``resume()``, which reports to a server that is already running:
``dashboard=True`` to the default local URL, or a URL to
another. A run never starts a server. The reporter below is the same wiring when the
caller wants to own the queue.

Run the server with ``python -m expect_observe_dashboard``, then
report a machine::

    reporter = DashboardReporter(machine.snapshot())
    machine.run(
        world,
        ctx,
        on_observe=reporter.on_observe,
        on_cycle=reporter.on_cycle,
    )
    reporter.close()

Or observations and cycles only, with the server URL named::

    reporter = DashboardReporter(url="http://127.0.0.1:8765")

Several machines, in one process or many, report to the same
server; each reporter is one execution, and reusing it across
``resume()`` keeps the execution whole.
"""

from expect_observe_dashboard.reporter import (
    AsyncDashboardReporter,
    DashboardReporter,
)
from expect_observe_dashboard.server import DashboardServer, serve
from expect_observe_dashboard.store import DashboardStore

__all__ = [
    "AsyncDashboardReporter",
    "DashboardReporter",
    "DashboardServer",
    "DashboardStore",
    "serve",
]
