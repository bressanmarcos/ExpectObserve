"""Watch a machine run: what ``dashboard`` on ``run()`` and ``resume()`` uses.

The core imports this module only when a call passes ``dashboard``,
so a run that leaves the argument off never loads this package. The
core resolves the argument with :func:`resolve_url` before the
execution starts, then wraps its loop in :func:`watch_sync` or
:func:`watch_async`, whose reporter subscribes to the machine.
Nothing here starts a server: watching reports to a dashboard that
is already running.
"""

import json
import urllib.request
import uuid
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Literal

from expect_observe import AsyncMachine, Machine
from expect_observe.errors import DashboardUnreachable
from expect_observe_dashboard._transport import checked_url
from expect_observe_dashboard.reporter import (
    AsyncDashboardReporter,
    DashboardReporter,
)
from expect_observe_dashboard.server import (
    DASHBOARD_SERVICE,
    DEFAULT_DASHBOARD_URL,
)

_PROBE_TIMEOUT = 2.0
"""Seconds the dashboard has to answer before the run is refused."""


@dataclass
class DashboardExecution:
    """Dashboard identity of one execution, kept across ``run()`` and ``resume()``.

    The machine creates one the first time watching is turned on,
    and keeps it for the rest of the execution.

    Attributes:
        run_id: Identity of the execution on the dashboard, so a pause and
            its continuation are one execution.
        seq: Last sequence reported for this execution, so a later stretch
            continues numbering where the previous one stopped.
    """

    run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    seq: int = 0


def resolve_url(dashboard: Literal[True] | str) -> str:
    """Resolve ``dashboard`` to the URL of a dashboard that is running.

    Never starts a server: start one with
    ``python -m expect_observe_dashboard`` or :class:`DashboardServer`.
    Asks the target's ``/healthz`` and refuses unless a dashboard
    answers. Called before the execution starts, so a rejected
    argument or a missing dashboard raises before the machine has
    run.

    Args:
        dashboard: ``True`` for the default local URL, or an http(s)
            URL.

    Returns:
        The URL reporters should post to.

    Raises:
        ValueError: If the URL is not http(s).
        DashboardUnreachable: If no dashboard answers at the URL.
    """
    url = DEFAULT_DASHBOARD_URL if dashboard is True else checked_url(dashboard)
    _require_dashboard(url)
    return url


def _require_dashboard(url: str) -> None:
    """Raise unless a dashboard answers ``/healthz`` at ``url``."""
    try:
        with urllib.request.urlopen(
            f"{url}/healthz", timeout=_PROBE_TIMEOUT
        ) as response:
            health = json.loads(response.read())
    except (OSError, ValueError) as exc:
        raise DashboardUnreachable(_unreachable(url, str(exc))) from exc
    if not isinstance(health, dict) or health.get("service") != DASHBOARD_SERVICE:
        raise DashboardUnreachable(_unreachable(url, "it is not a dashboard"))


def _unreachable(url: str, reason: str) -> str:
    """Message for a dashboard target that did not answer as one."""
    return (
        f"no ExpectObserve dashboard answered at {url} ({reason}), so the "
        "run did not start. Start one with python -m "
        "expect_observe_dashboard, or pass the URL of one that is running."
    )


@contextmanager
def watch_sync(
    execution: DashboardExecution, machine: Machine, url: str
) -> Generator[None]:
    """Report ``machine`` to ``url`` for one stretch of the execution.

    This stretch gets its own reporter, subscribed after the caller's
    subscribers, and its queue is flushed when the stretch ends,
    anomaly included.
    """
    reporter = DashboardReporter(
        machine, url=url, run_id=execution.run_id, seq=execution.seq
    )
    try:
        yield
    finally:
        try:
            reporter.close()
        finally:
            execution.seq = reporter.seq


@asynccontextmanager
async def watch_async(
    execution: DashboardExecution, machine: AsyncMachine, url: str
) -> AsyncGenerator[None]:
    """Async twin of :func:`watch_sync`.

    The reporter is the async one, and its queue is closed with
    ``await``.
    """
    reporter = AsyncDashboardReporter(
        machine, url=url, run_id=execution.run_id, seq=execution.seq
    )
    try:
        yield
    finally:
        try:
            await reporter.close()
        finally:
            execution.seq = reporter.seq
