"""Watch ExpectObserve machines run, from a local web page.

The core library stays dependency-free and knows nothing of this
package. A reporter consumes the ``on_cycle`` callback, enqueues
each cycle, and posts batches from a separate thread or task, so
watching never takes time from the watched machine. The server
keeps executions in memory, derives dynamic edges from the
observed flow, and serves one page: execution list, declared
graph with the latest observed state lit, and the current cycle
with its evidence.

Run the server with ``python -m expect_observe_dashboard``, then
report a machine::

    reporter = DashboardReporter(machine)
    machine.run(world, ctx, on_cycle=reporter)
    reporter.close()

Several machines, in one process or many, report to the same
server; each reporter is one execution, and reusing it across
``resume()`` keeps the execution whole.
"""

from expect_observe_dashboard.reporter import (
    AsyncDashboardReporter,
    DashboardReporter,
)
from expect_observe_dashboard.server import (
    DashboardServer,
    DashboardStore,
    serve,
)

__all__ = [
    "AsyncDashboardReporter",
    "DashboardReporter",
    "DashboardServer",
    "DashboardStore",
    "serve",
]
