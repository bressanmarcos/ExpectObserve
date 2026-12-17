"""Reporters that turn the two callbacks into dashboard batches.

``DashboardReporter`` is the synchronous callback pair.
``AsyncDashboardReporter`` is the asynchronous twin. Each one
encodes the callback value, queues it, and leaves posting to a
separate thread or task. The machine never waits on the dashboard,
and a failed post never raises into the run.
"""

import asyncio
import threading
import time
from typing import Any
from urllib.parse import quote

from expect_observe import Cycle, MachineSnapshot, Observation
from expect_observe_dashboard.queue import ReportQueue
from expect_observe_dashboard.records import cycle_record, observation_record
from expect_observe_dashboard.server import DEFAULT_DASHBOARD_URL
from expect_observe_dashboard.transport import BatchSender, checked_url, post_json

DASHBOARD_FLUSH_TIMEOUT = 2.0
"""Seconds ``close`` waits for the last batch.

Short on purpose: a dashboard that is down must not hold the run.
"""


def _checked_snapshot(snapshot: MachineSnapshot | None) -> MachineSnapshot | None:
    """Accept a snapshot or ``None``, never a machine or a URL."""
    if snapshot is not None and not isinstance(snapshot, MachineSnapshot):
        raise TypeError(
            "snapshot must be a MachineSnapshot from machine.snapshot() or None"
        )
    return snapshot


def _checked_bounds(queue_size: int, batch_size: int, timeout: float) -> None:
    """Reject a non-positive queue, batch, or timeout."""
    if queue_size < 1:
        raise ValueError("queue_size must be at least 1")
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    if timeout <= 0:
        raise ValueError("timeout must be positive")


class _Reporter:
    """Shared queue, sender, and batch post for both reporters."""

    def __init__(
        self,
        snapshot: MachineSnapshot | None = None,
        *,
        url: str = DEFAULT_DASHBOARD_URL,
        run_id: str | None = None,
        seq: int = 0,
        queue_size: int = 1000,
        batch_size: int = 50,
        timeout: float = DASHBOARD_FLUSH_TIMEOUT,
        sender: BatchSender | None = None,
    ) -> None:
        """Bind one execution to one dashboard URL.

        Args:
            snapshot: Declared shape from ``machine.snapshot()``,
                or ``None`` to report observations and cycles only.
            url: Base URL of the dashboard server.
            run_id: Identity of this job on the dashboard. Generated
                when omitted. Reuse the identity across ``resume()``
                stretches of one job, on this reporter or the next.
            seq: Last sequence already reported for ``run_id``. The
                next record continues after it. A new reporter for a
                resumed job passes the previous reporter's sequence
                so the dashboard keeps one ordered execution.
            queue_size: Most records held waiting to be posted. When
                the queue is full the oldest record is dropped and
                counted in :attr:`dropped`.
            batch_size: Most records posted in one request.
            timeout: Seconds one post may take before it is dropped.
            sender: Transport. The default posts JSON over HTTP.

        Raises:
            TypeError: If ``snapshot`` is not a ``MachineSnapshot``
                or ``None``. Pass ``machine.snapshot()``, not the
                machine, and pass the server URL as ``url``.
            ValueError: If the URL is not http or https, or a bound
                is not positive.
        """
        _checked_bounds(queue_size, batch_size, timeout)
        self._url = checked_url(url)
        self._timeout = timeout
        self._sender = sender or post_json
        self._queue = ReportQueue(
            _checked_snapshot(snapshot),
            run_id=run_id,
            seq=seq,
            queue_size=queue_size,
            batch_size=batch_size,
        )

    @property
    def run_id(self) -> str:
        """Identity of this job on the dashboard."""
        return self._queue.run_id

    @property
    def seq(self) -> int:
        """Last sequence number assigned to a record of this job."""
        return self._queue.seq

    @property
    def dropped(self) -> int:
        """Records lost to a full queue or a failed post."""
        return self._queue.dropped

    @property
    def sent(self) -> int:
        """Records the dashboard accepted."""
        return self._queue.sent

    @property
    def _endpoint(self) -> str:
        """URL batches for this run are posted to."""
        return f"{self._url}/api/runs/{quote(self.run_id, safe='')}/cycles"

    def _post_batch(self, batch: list[Any], closing: bool) -> None:
        """Post one batch, swallowing and counting any failure."""
        if not batch and not closing:
            return
        if self._queue.should_skip_close(batch, closing):
            return
        try:
            self._sender(
                self._endpoint,
                self._queue.payload(batch, closing),
                self._timeout,
            )
        except Exception:
            self._queue.note_failure(batch)
        else:
            self._queue.note_success(batch, closing)
        finally:
            self._queue.finish_post()


class DashboardReporter(_Reporter):
    """Report a synchronous machine without taking its cycle.

    Pass :meth:`on_observe` and :meth:`on_cycle`, or the reporter
    itself, as those two callbacks. ``on_observe`` enqueues the
    decided state before ``act()`` runs. ``on_cycle`` replaces that
    same turn with the finished cycle. The callback enqueues and
    returns; a daemon thread posts batches. Call :meth:`close`
    after the run to flush the last records and mark the execution
    ended, with a short timeout so a dead dashboard cannot hold
    the process.
    """

    def __init__(
        self,
        snapshot: MachineSnapshot | None = None,
        *,
        url: str = DEFAULT_DASHBOARD_URL,
        run_id: str | None = None,
        seq: int = 0,
        queue_size: int = 1000,
        batch_size: int = 50,
        timeout: float = DASHBOARD_FLUSH_TIMEOUT,
        sender: BatchSender | None = None,
    ) -> None:
        """Create the reporter and start its posting thread.

        Arguments are the declared snapshot, the dashboard URL, and
        the queue bounds. ``seq`` continues a job a previous reporter
        already started. The machine itself is not accepted.
        """
        super().__init__(
            snapshot,
            url=url,
            run_id=run_id,
            seq=seq,
            queue_size=queue_size,
            batch_size=batch_size,
            timeout=timeout,
            sender=sender,
        )
        self._wake = threading.Condition(self._queue.lock)
        self._thread = threading.Thread(
            target=self._work,
            name=f"expect-observe-dashboard-{self.run_id[:8]}",
            daemon=True,
        )
        self._thread.start()

    def __call__(self, event: Cycle | Observation) -> None:
        """Enqueue one observation or cycle. This is both callbacks."""
        if isinstance(event, Observation):
            self.on_observe(event)
        else:
            self.on_cycle(event)

    def on_observe(self, observation: Observation) -> None:
        """Enqueue one observation and return immediately."""
        self._queue.enqueue(observation_record(observation), complete=False)
        with self._wake:
            self._wake.notify()

    def on_cycle(self, cycle: Cycle) -> None:
        """Enqueue one finished cycle and return immediately."""
        self._queue.enqueue(cycle_record(cycle), complete=True)
        with self._wake:
            self._wake.notify()

    def flush(self, timeout: float = DASHBOARD_FLUSH_TIMEOUT) -> bool:
        """Wait until queued records are posted or ``timeout`` passes.

        Returns:
            Whether the queue drained in time.
        """
        deadline = time.monotonic() + timeout
        while not self._queue.drained():
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)
        return True

    def close(self, timeout: float = DASHBOARD_FLUSH_TIMEOUT) -> bool:
        """Mark the execution ended and flush, bounded by ``timeout``.

        Returns:
            Whether everything, including the closing batch, was
            posted in time. A dead dashboard returns ``False``
            instead of holding the caller.
        """
        with self._wake:
            self._queue.mark_closed()
            self._wake.notify()
        deadline = time.monotonic() + timeout
        while True:
            done = self._queue.close_sent or not self._queue.ever_enqueued
            if done and self._queue.drained():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)

    def _work(self) -> None:
        """Post batches until the run is closed and drained."""
        while True:
            with self._wake:
                while not self._queue.has_records() and not self._queue.closed:
                    self._wake.wait()
                if (
                    self._queue.closed
                    and not self._queue.has_records()
                    and self._queue.close_sent
                ):
                    return
                if self._queue.closed and not self._queue.ever_enqueued:
                    return
            batch, closing = self._queue.take_batch()
            if not batch and not closing:
                continue
            self._post_batch(batch, closing)
            if closing:
                return


class AsyncDashboardReporter(_Reporter):
    """Report an asynchronous machine without taking its cycle.

    Pass :meth:`on_observe` and :meth:`on_cycle`, or the reporter
    itself, as those two callbacks. The async callback enqueues and
    returns; a separate task posts batches, with the network call
    itself in a thread so the event loop never waits on the
    dashboard. Await :meth:`close` after the run to flush the last
    records and mark the execution ended.
    """

    _task: asyncio.Task[None] | None = None
    _wake_event: asyncio.Event | None = None

    async def __call__(self, event: Cycle | Observation) -> None:
        """Enqueue one observation or cycle. This is both callbacks."""
        if isinstance(event, Observation):
            await self.on_observe(event)
        else:
            await self.on_cycle(event)

    async def on_observe(self, observation: Observation) -> None:
        """Enqueue one observation and return without awaiting network."""
        self._queue.enqueue(observation_record(observation), complete=False)
        self._ensure_task()
        if self._wake_event is not None:
            self._wake_event.set()

    async def on_cycle(self, cycle: Cycle) -> None:
        """Enqueue one finished cycle and return without awaiting network."""
        self._queue.enqueue(cycle_record(cycle), complete=True)
        self._ensure_task()
        if self._wake_event is not None:
            self._wake_event.set()

    async def flush(self, timeout: float = DASHBOARD_FLUSH_TIMEOUT) -> bool:
        """Wait until queued records are posted or ``timeout`` passes.

        Returns:
            Whether the queue drained in time.
        """
        deadline = asyncio.get_running_loop().time() + timeout
        while not self._queue.drained():
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(0.005)
        return True

    async def close(self, timeout: float = DASHBOARD_FLUSH_TIMEOUT) -> bool:
        """Mark the execution ended and flush, bounded by ``timeout``.

        Returns:
            Whether everything, including the closing batch, was
            posted in time.
        """
        self._queue.mark_closed()
        if not self._queue.ever_enqueued:
            return True
        self._ensure_task()
        if self._wake_event is not None:
            self._wake_event.set()
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            if self._queue.close_sent and self._queue.drained():
                return True
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(0.005)

    def _ensure_task(self) -> None:
        """Start the posting task on the running loop if needed."""
        if self._task is None or self._task.done():
            self._wake_event = asyncio.Event()
            self._task = asyncio.create_task(self._work())

    async def _work(self) -> None:
        """Post batches until closed, or idle long enough to rest.

        Resting matters: a reporter nobody closes must not leave a
        pending task behind when the loop ends. A later cycle, for
        example after ``resume()``, starts a fresh task.
        """
        while True:
            has_work = self._queue.has_records() or self._queue.closed
            if not has_work:
                assert self._wake_event is not None
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=0.5)
                except TimeoutError:
                    return
                self._wake_event.clear()
                continue
            batch, closing = self._queue.take_batch()
            if not batch and not closing:
                continue
            await asyncio.to_thread(self._post_batch, batch, closing)
            if closing:
                return
