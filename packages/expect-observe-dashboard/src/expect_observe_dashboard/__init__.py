"""Watch ExpectObserve machines run, from a local web page.

The core library stays dependency-free. It imports this package
only when ``run()`` or ``one_step()`` is called with ``dashboard``
set. A reporter takes the machine, reads its declared shape from
``machine.snapshot()``, and subscribes to its ``on_observe`` and
``on_cycle``: each observation is enqueued as soon as the state is
decided and the turn is replaced when the cycle finishes, and
batches are posted from a separate thread or task, so watching
never takes time from the watched machine. The server keeps
executions in memory, derives dynamic edges from the observed flow,
and serves one page: execution list, graph with the latest observed
state lit, and the current state with its evidence.

The usual way is the ``dashboard`` argument of ``run()`` and
``one_step()``, which reports to a server that is already running:
``dashboard=True`` to the default local URL, or a URL to another.
A run never starts a server. The reporter below is the same wiring
when the caller wants to own the queue.

Run the server with ``python -m expect_observe_dashboard``, then
report a machine::

    reporter = DashboardReporter(machine)
    machine.run(world, ctx)
    reporter.close()

Several machines, in one process or many, report to the same
server; each reporter is one execution, and reusing it across the calls
that continue a handoff pause keeps the execution whole.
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
