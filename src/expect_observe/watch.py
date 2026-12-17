"""Wire ``dashboard`` on ``run()`` and ``resume()`` to the extra.

The module is named ``watch`` so the core wheel does not carry a
path containing ``dashboard``. It is imported only when a call
passes ``dashboard``. The dashboard package itself is imported
only inside :func:`prepare_dashboard`, so a run that leaves the
argument off never loads it. The extra, when missing, becomes
:class:`DashboardNotInstalled` and the run does not start.
"""

import errno
import threading
import urllib.parse
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from expect_observe import Cycle, MachineSnapshot, Observation
from expect_observe.errors import (
    DASHBOARD_INSTALL_COMMAND,
    DashboardNotInstalled,
    DashboardPortInUse,
)

# One local server per (host, requested port) in this process.
# Port 0 is its own key: the first request picks a free port and
# later requests with 0 reuse it, so several executions share one
# dashboard. A run never stops that server. Only the reporter
# queue for that run closes.
_SERVERS: dict[tuple[str, int], Any] = {}
_ANNOUNCED: set[str] = set()
_SERVERS_LOCK = threading.Lock()
_API: "_DashboardApi | None" = None


class _RunIdentity(Protocol):
    """The machine fields reporting needs, and nothing else."""

    @property
    def run_id(self) -> str | None:
        """Dashboard identity of this job, if one was generated."""

    def snapshot(self) -> MachineSnapshot:
        """Declared shape sent with the first batch."""

    def _assign_run_id(self, run_id: str) -> None:
        """Store the id the first time watching is turned on."""

    def _dashboard_sequence(self) -> int:
        """Last sequence already reported for this job."""

    def _note_dashboard_seq(self, seq: int) -> None:
        """Remember how far reporting got, for the next stretch."""


class _DashboardApi:
    """Symbols from the extra, loaded once the extra is present."""

    def __init__(self) -> None:
        """Import the extra. The caller turns ImportError into the named one."""
        from expect_observe_dashboard.reporter import (
            DASHBOARD_FLUSH_TIMEOUT,
            AsyncDashboardReporter,
            DashboardReporter,
        )
        from expect_observe_dashboard.server import (
            DASHBOARD_ANNOUNCEMENT,
            DEFAULT_DASHBOARD_HOST,
            DEFAULT_DASHBOARD_PORT,
            DashboardServer,
        )
        from expect_observe_dashboard.transport import checked_url

        self.reporter = DashboardReporter
        self.async_reporter = AsyncDashboardReporter
        self.server = DashboardServer
        self.host = DEFAULT_DASHBOARD_HOST
        self.port = DEFAULT_DASHBOARD_PORT
        self.announcement = DASHBOARD_ANNOUNCEMENT
        self.checked_url = checked_url
        self.flush_timeout = DASHBOARD_FLUSH_TIMEOUT


def prepare_dashboard(dashboard: bool | int | str) -> str:
    """Resolve ``dashboard`` to a URL, starting a local server if needed.

    Called before the job starts. A missing extra or a taken default
    port raises here, and the machine has not run.

    Args:
        dashboard: ``True``, a port, or an http(s) URL. ``False`` and
            ``None`` never reach this function.

    Returns:
        The URL reporters should post to. A local server's URL is
        the one it actually bound, which matters when the requested
        port was ``0``.

    Raises:
        DashboardNotInstalled: If the extra is not installed.
        DashboardPortInUse: If a requested port other than ``0``
            is already taken. Port ``0`` is the only value that
            picks a free port.
        TypeError: If ``dashboard`` is not a bool, port, or URL.
        ValueError: If a port is negative, or a URL is not http(s).
    """
    _reject_bad_dashboard(dashboard)
    api = _dashboard_api()
    return _resolve_url(api, dashboard)


def open_sync_dashboard(
    machine: _RunIdentity,
    url: str,
    on_observe: Callable[[Observation], None] | None,
    on_cycle: Callable[[Cycle], None] | None,
) -> "_SyncSession":
    """Build this stretch's reporter and compose it with the caller.

    The snapshot is taken from the machine. ``run_id`` is generated
    on the first watched stretch and reused after that. ``seq``
    continues where the previous reporter of this job stopped.
    """
    api = _dashboard_api()
    run_id, seq = _ensure_run_id(machine)
    reporter = api.reporter(
        machine.snapshot(),
        url=url,
        run_id=run_id,
        seq=seq,
    )
    return _SyncSession(
        machine,
        reporter,
        _compose_sync(on_observe, reporter.on_observe),
        _compose_sync(on_cycle, reporter.on_cycle),
        api.flush_timeout,
    )


def open_async_dashboard(
    machine: _RunIdentity,
    url: str,
    on_observe: Callable[[Observation], Awaitable[None]] | None,
    on_cycle: Callable[[Cycle], Awaitable[None]] | None,
) -> "_AsyncSession":
    """Async twin of :func:`open_sync_dashboard`.

    The server, when this process started one, is the same threaded
    server the sync machine uses. The reporter is the async one.
    """
    api = _dashboard_api()
    run_id, seq = _ensure_run_id(machine)
    reporter = api.async_reporter(
        machine.snapshot(),
        url=url,
        run_id=run_id,
        seq=seq,
    )
    return _AsyncSession(
        machine,
        reporter,
        _compose_async(on_observe, reporter.on_observe),
        _compose_async(on_cycle, reporter.on_cycle),
        api.flush_timeout,
    )


class _SyncSession:
    """One sync stretch: composed callbacks, and a close for its queue."""

    def __init__(
        self,
        machine: _RunIdentity,
        reporter: Any,
        on_observe: Callable[[Observation], None],
        on_cycle: Callable[[Cycle], None],
        flush_timeout: float,
    ) -> None:
        """Hold the reporter until :meth:`close`."""
        self._machine = machine
        self._reporter = reporter
        self.on_observe = on_observe
        self.on_cycle = on_cycle
        self._flush_timeout = flush_timeout

    def close(self) -> None:
        """Flush this stretch's queue. The shared server stays up."""
        try:
            self._reporter.close(self._flush_timeout)
        finally:
            self._machine._note_dashboard_seq(self._reporter.seq)


class _AsyncSession:
    """One async stretch: composed callbacks, and a close for its queue."""

    def __init__(
        self,
        machine: _RunIdentity,
        reporter: Any,
        on_observe: Callable[[Observation], Awaitable[None]],
        on_cycle: Callable[[Cycle], Awaitable[None]],
        flush_timeout: float,
    ) -> None:
        """Hold the reporter until :meth:`close`."""
        self._machine = machine
        self._reporter = reporter
        self.on_observe = on_observe
        self.on_cycle = on_cycle
        self._flush_timeout = flush_timeout

    async def close(self) -> None:
        """Flush this stretch's queue. The shared server stays up."""
        try:
            await self._reporter.close(self._flush_timeout)
        finally:
            self._machine._note_dashboard_seq(self._reporter.seq)


def _reject_bad_dashboard(dashboard: bool | int | str) -> None:
    """Reject a value that cannot name a dashboard, before any import.

    ``True`` is an ``int`` in Python, and ``False`` equals ``0``.
    Bools are decided by identity so ``False`` cannot become port 0.
    Callers already keep ``False`` and ``None`` out of this function.
    """
    if dashboard is True or isinstance(dashboard, str):
        return
    if isinstance(dashboard, bool):
        raise TypeError("dashboard must be True, False, a port, or an http(s) URL")
    if isinstance(dashboard, int):
        if dashboard < 0:
            raise ValueError(
                "dashboard port must be 0 or positive. "
                "0 is the only port that picks a free one"
            )
        return
    raise TypeError("dashboard must be True, False, a port, or an http(s) URL")


def _dashboard_api() -> _DashboardApi:
    """Load the extra once, or raise the named error with the install command."""
    global _API
    if _API is not None:
        return _API
    try:
        api = _DashboardApi()
    except ImportError as exc:
        raise DashboardNotInstalled(
            "the dashboard extra is not installed, so the run did not "
            f"start. Install it with: {DASHBOARD_INSTALL_COMMAND}"
        ) from exc
    _API = api
    return api


def _resolve_url(api: _DashboardApi, dashboard: bool | int | str) -> str:
    """Turn the argument into the URL a reporter posts to."""
    if dashboard is True:
        return _local_url(api, api.host, api.port)
    # Bool is a subclass of int, and False equals 0. Exclude bools
    # so False cannot ask for a free port. 0 is the only integer
    # that asks the OS for one. Any other port is used as given.
    if isinstance(dashboard, int) and not isinstance(dashboard, bool):
        return _local_url(api, api.host, dashboard)
    if not isinstance(dashboard, str):
        raise TypeError("dashboard must be True, False, a port, or an http(s) URL")
    return _url_target(api, dashboard)


def _url_target(api: _DashboardApi, url: str) -> str:
    """Report to ``url``, or bind locally when its port is explicitly 0."""
    normalized = api.checked_url(url)
    parsed = urllib.parse.urlparse(normalized)
    # Port 0 on a URL is the explicit request for any free port.
    # Any other port reports to a dashboard that is already running
    # and does not start one.
    if parsed.port != 0:
        return normalized
    host = parsed.hostname
    if not host:
        raise ValueError("dashboard url must be an http or https URL")
    return _local_url(api, host, 0)


def _local_url(api: _DashboardApi, host: str, port: int) -> str:
    """URL of the local server for this host and requested port."""
    return _bind_local(api, host, port).url


def _bind_local(api: _DashboardApi, host: str, port: int) -> Any:
    """Start or reuse the local server. Never opens a browser.

    A taken port raises :class:`DashboardPortInUse`. The server is
    left running after the run so other executions, and the person
    watching, can still use it.
    """
    with _SERVERS_LOCK:
        existing = _SERVERS.get((host, port))
        if existing is not None:
            return existing
        try:
            server = api.server(host, port).start()
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            raise DashboardPortInUse(
                f"dashboard port {port} on {host} is already in use, "
                "so the run did not start. The default port is not "
                "replaced with another one. Pass 0, or a URL with "
                "port 0, to take any free port, or pass the URL of a "
                "dashboard that is already running."
            ) from exc
        _SERVERS[(host, port)] = server
        actual = urllib.parse.urlparse(server.url).port
        if isinstance(actual, int) and actual != port:
            _SERVERS[(host, actual)] = server
        _announce(api, server.url)
        return server


def _announce(api: _DashboardApi, url: str) -> None:
    """Print the dashboard URL once. This never opens a browser."""
    if url in _ANNOUNCED:
        return
    _ANNOUNCED.add(url)
    print(api.announcement.format(url=url), flush=True)


def _ensure_run_id(machine: _RunIdentity) -> tuple[str, int]:
    """Return the job's id and the sequence the next record continues from."""
    if machine.run_id is None:
        machine._assign_run_id(uuid.uuid4().hex)
    run_id = machine.run_id
    assert run_id is not None  # assigned on the line above, or already stored
    return run_id, machine._dashboard_sequence()


def _compose_sync(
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
        first = _call_both(lambda: user(event), lambda: dashboard(event))
        if first is not None:
            raise first

    return both


def _compose_async(
    user: Callable[[Any], Awaitable[None]] | None,
    dashboard: Callable[[Any], Awaitable[None]],
) -> Callable[[Any], Awaitable[None]]:
    """Async twin of :func:`_compose_sync`."""
    if user is None:
        return dashboard

    async def both(event: Any) -> None:
        first: BaseException | None = None
        try:
            await user(event)
        except BaseException as exc:
            first = exc
        try:
            await dashboard(event)
        except BaseException as exc:
            if first is None:
                first = exc
        if first is not None:
            raise first

    return both


def _call_both(
    first_call: Callable[[], None],
    second_call: Callable[[], None],
) -> BaseException | None:
    """Run both calls and return the first exception, if either raised."""
    first: BaseException | None = None
    try:
        first_call()
    except BaseException as exc:
        first = exc
    try:
        second_call()
    except BaseException as exc:
        if first is None:
            first = exc
    return first
