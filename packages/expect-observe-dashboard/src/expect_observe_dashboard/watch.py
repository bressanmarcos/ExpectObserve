"""Watch a machine run: what ``dashboard`` on ``run()`` and ``resume()`` uses.

The core imports this module only when a call passes ``dashboard``,
so a run that leaves the argument off never loads this package. The
core resolves the argument with :func:`resolve_url` before the
execution starts, then wraps its loop in :func:`watch_sync` or
:func:`watch_async`. Nothing here starts a server: watching reports
to a dashboard that is already running.
"""

import json
import urllib.request
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, Literal

from expect_observe import Cycle, MachineSnapshot, Observation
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
    execution: DashboardExecution,
    snapshot: Callable[[], MachineSnapshot],
    url: str,
    on_observe: Callable[[Observation], None] | None,
    on_cycle: Callable[[Cycle], None] | None,
) -> Generator[
    tuple[Callable[[Observation], None] | None, Callable[[Cycle], None] | None]
]:
    """Yield the callbacks this stretch runs with, reporting to ``url``.

    This stretch gets its own reporter, composed after the caller's
    callbacks, and its queue is flushed when the stretch ends,
    anomaly included.
    """
    reporter = DashboardReporter(
        snapshot(), url=url, run_id=execution.run_id, seq=execution.seq
    )
    try:
        yield (
            compose_sync(on_observe, reporter.on_observe),
            compose_sync(on_cycle, reporter.on_cycle),
        )
    finally:
        try:
            reporter.close()
        finally:
            execution.seq = reporter.seq


def compose_sync(
    user: Callable[[Any], None] | None,
    dashboard: Callable[[Any], None],
) -> Callable[[Any], None]:
    """Call the user's callback, then the dashboard, then re-raise the first.

    Both run even when the first raises, so a failing watcher still
    leaves the observation on the dashboard. The exception that
    happened first is the one the run sees.
    """
    if user is None:
        return dashboard

    def both(event: Any) -> None:
        first = _FirstError()
        with first:
            user(event)
        with first:
            dashboard(event)
        first.reraise()

    return both


@asynccontextmanager
async def watch_async(
    execution: DashboardExecution,
    snapshot: Callable[[], MachineSnapshot],
    url: str,
    on_observe: Callable[[Observation], Awaitable[None]] | None,
    on_cycle: Callable[[Cycle], Awaitable[None]] | None,
) -> AsyncGenerator[
    tuple[
        Callable[[Observation], Awaitable[None]] | None,
        Callable[[Cycle], Awaitable[None]] | None,
    ]
]:
    """Async twin of :func:`watch_sync`.

    The reporter is the async one, and its queue is closed with
    ``await``.
    """
    reporter = AsyncDashboardReporter(
        snapshot(), url=url, run_id=execution.run_id, seq=execution.seq
    )
    try:
        yield (
            compose_async(on_observe, reporter.on_observe),
            compose_async(on_cycle, reporter.on_cycle),
        )
    finally:
        try:
            await reporter.close()
        finally:
            execution.seq = reporter.seq


def compose_async(
    user: Callable[[Any], Awaitable[None]] | None,
    dashboard: Callable[[Any], Awaitable[None]],
) -> Callable[[Any], Awaitable[None]]:
    """Async twin of :func:`compose_sync`."""
    if user is None:
        return dashboard

    async def both(event: Any) -> None:
        first = _FirstError()
        with first:
            await user(event)
        with first:
            await dashboard(event)
        first.reraise()

    return both


class _FirstError:
    """Swallow exceptions across several blocks, keeping the first one."""

    def __init__(self) -> None:
        self._error: BaseException | None = None

    def __enter__(self) -> None:
        return None

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        if self._error is None:
            self._error = error
        return True

    def reraise(self) -> None:
        """Raise the first exception, if any block raised."""
        if self._error is not None:
            raise self._error
