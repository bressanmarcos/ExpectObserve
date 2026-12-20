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
from expect_observe_dashboard._queue import ReportQueue
from expect_observe_dashboard._records import cycle_record, observation_record
from expect_observe_dashboard._transport import BatchSender, checked_url, post_json
from expect_observe_dashboard.server import DEFAULT_DASHBOARD_URL

_FLUSH_TIMEOUT = 2.0
"""Seconds one post may take, and ``close`` waits for the last batch.

Short on purpose: a dashboard that is down must not hold the run.
"""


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
        timeout: float = _FLUSH_TIMEOUT,
        sender: BatchSender | None = None,
    ) -> None:
        """Bind one execution to one dashboard URL.

        Args:
            snapshot: Declared shape from ``machine.snapshot()``,
                or ``None`` to report observations and cycles only.
            url: Base URL of the dashboard server.
            run_id: Identity of this execution on the dashboard. Generated
                when omitted. Reuse the identity across ``resume()``
                stretches of one execution, on this reporter or the next.
            seq: Last sequence already reported for ``run_id``. The
                next record continues after it. A new reporter for a
                resumed execution passes the previous reporter's sequence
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
        self._start()

    @property
    def run_id(self) -> str:
        """Identity of this execution on the dashboard."""
        return self._queue.run_id

    @property
    def seq(self) -> int:
        """Last sequence number assigned to a record of this execution."""
        return self._queue.seq

    @property
    def dropped(self) -> int:
        """Records lost to a full queue or a failed post."""
        return self._queue.dropped

    @property
    def sent(self) -> int:
        """Records the dashboard accepted."""
        return self._queue.sent

    def _start(self) -> None:
        """Prepare the worker that posts batches."""
        raise NotImplementedError

    def _wake(self) -> None:
        """Tell the worker a record or the close is waiting."""
        raise NotImplementedError

    def _enqueue(self, event: Cycle | Observation) -> None:
        """Queue one callback value and wake the worker.

        An observation opens the turn; the finished cycle replaces it.
        """
        if isinstance(event, Observation):
            self._queue.enqueue(observation_record(event), complete=False)
        else:
            self._queue.enqueue(cycle_record(event), complete=True)
        self._wake()

    def _has_work(self) -> bool:
        """Whether a record or the close is waiting to be posted."""
        return self._queue.has_records() or self._queue.closed

    def _post_next(self) -> bool:
        """Post the next batch. Returns whether it closed the run."""
        batch, closing = self._queue.take_batch()
        self._post_batch(batch, closing)
        return closing

    def _close_done(self) -> bool:
        """Whether the closing batch went out, or none was needed."""
        sent = self._queue.close_sent or not self._queue.ever_enqueued
        return sent and self._queue.drained()

    @property
    def _endpoint(self) -> str:
        """URL batches for this run are posted to."""
        return f"{self._url}/api/runs/{quote(self.run_id, safe='')}/records"

    def _post_batch(self, batch: list[Any], closing: bool) -> None:
        """Post one batch, swallowing and counting any failure."""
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


def _checked_bounds(queue_size: int, batch_size: int, timeout: float) -> None:
    """Reject a non-positive queue, batch, or timeout."""
    if queue_size < 1:
        raise ValueError("queue_size must be at least 1")
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    if timeout <= 0:
        raise ValueError("timeout must be positive")


def _checked_snapshot(snapshot: MachineSnapshot | None) -> MachineSnapshot | None:
    """Accept a snapshot or ``None``, never a machine or a URL."""
    if snapshot is not None and not isinstance(snapshot, MachineSnapshot):
        raise TypeError(
            "snapshot must be a MachineSnapshot from machine.snapshot() or None"
        )
    return snapshot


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

    def __call__(self, event: Cycle | Observation) -> None:
        """Enqueue one observation or cycle. This is both callbacks."""
        self._enqueue(event)

    def on_observe(self, observation: Observation) -> None:
        """Enqueue one observation and return immediately."""
        self._enqueue(observation)

    def on_cycle(self, cycle: Cycle) -> None:
        """Enqueue one finished cycle and return immediately."""
        self._enqueue(cycle)

    def close(self, timeout: float = _FLUSH_TIMEOUT) -> bool:
        """Mark the execution ended and flush, bounded by ``timeout``.

        Returns:
            Whether everything, including the closing batch, was
            posted in time. A dead dashboard returns ``False``
            instead of holding the caller.
        """
        self._queue.mark_closed()
        self._wake()
        deadline = time.monotonic() + timeout
        while not self._close_done():
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)
        return True

    def _start(self) -> None:
        """Start the daemon thread that posts batches."""
        self._condition = threading.Condition(self._queue.lock)
        self._thread = threading.Thread(
            target=self._work,
            name=f"expect-observe-dashboard-{self.run_id[:8]}",
            daemon=True,
        )
        self._thread.start()

    def _wake(self) -> None:
        """Wake the posting thread."""
        with self._condition:
            self._condition.notify()

    def _work(self) -> None:
        """Post batches until the run is closed and drained."""
        while True:
            with self._condition:
                while not self._has_work():
                    self._condition.wait()
            if self._post_next():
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

    async def __call__(self, event: Cycle | Observation) -> None:
        """Enqueue one observation or cycle. This is both callbacks."""
        self._enqueue(event)

    async def on_observe(self, observation: Observation) -> None:
        """Enqueue one observation and return without awaiting network."""
        self._enqueue(observation)

    async def on_cycle(self, cycle: Cycle) -> None:
        """Enqueue one finished cycle and return without awaiting network."""
        self._enqueue(cycle)

    async def close(self, timeout: float = _FLUSH_TIMEOUT) -> bool:
        """Mark the execution ended and flush, bounded by ``timeout``.

        Returns:
            Whether everything, including the closing batch, was
            posted in time.
        """
        self._queue.mark_closed()
        if self._close_done():
            return True
        self._wake()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not self._close_done():
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(0.005)
        return True

    def _start(self) -> None:
        """Defer the posting task until a running loop has work."""
        self._task: asyncio.Task[None] | None = None
        self._wake_event = asyncio.Event()

    def _wake(self) -> None:
        """Start the posting task on the running loop if needed, and wake it."""
        if self._task is None or self._task.done():
            self._wake_event = asyncio.Event()
            self._task = asyncio.create_task(self._work())
        self._wake_event.set()

    async def _work(self) -> None:
        """Post batches until closed, or idle long enough to rest.

        Resting matters: a reporter nobody closes must not leave a
        pending task behind when the loop ends. A later cycle, for
        example after ``resume()``, starts a fresh task.
        """
        while True:
            if not self._has_work():
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=0.5)
                except TimeoutError:
                    return
                self._wake_event.clear()
                continue
            if await asyncio.to_thread(self._post_next):
                return
