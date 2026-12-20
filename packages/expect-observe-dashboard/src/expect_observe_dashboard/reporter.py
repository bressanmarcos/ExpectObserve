"""Reporters that subscribe to a machine and turn its events into dashboard batches.

``DashboardReporter`` watches a :class:`Machine`.
``AsyncDashboardReporter`` is the twin for an :class:`AsyncMachine`.
Each one takes the machine's snapshot, subscribes to its
``on_observe`` and ``on_cycle``, queues every event, and leaves
posting to a separate thread or task. The machine never waits on the
dashboard, and a failed post never raises into the run.
"""

import asyncio
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from expect_observe import AsyncMachine, Cycle, Machine, Observation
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

    _machine_type: type[Machine | AsyncMachine]

    def __init__(
        self,
        machine: Machine | AsyncMachine,
        *,
        url: str = DEFAULT_DASHBOARD_URL,
        run_id: str | None = None,
        seq: int = 0,
        queue_size: int = 1000,
        batch_size: int = 50,
        timeout: float = _FLUSH_TIMEOUT,
        sender: BatchSender | None = None,
    ) -> None:
        """Watch ``machine`` and report it to one dashboard URL.

        Takes the machine's snapshot now and subscribes to its
        ``on_observe`` and ``on_cycle`` until :meth:`close`.

        Args:
            machine: The machine to watch.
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
            TypeError: If ``machine`` is not the kind this reporter
                watches: a :class:`Machine` for
                :class:`DashboardReporter`, an :class:`AsyncMachine`
                for :class:`AsyncDashboardReporter`.
            ValueError: If the URL is not http or https, or a bound
                is not positive.
        """
        if not isinstance(machine, self._machine_type):
            raise TypeError(
                f"{type(self).__name__} watches a {self._machine_type.__name__}"
            )
        _checked_bounds(queue_size, batch_size, timeout)
        self._url = checked_url(url)
        self._timeout = timeout
        self._sender = sender or post_json
        self._queue = ReportQueue(
            machine.snapshot(),
            run_id=run_id,
            seq=seq,
            queue_size=queue_size,
            batch_size=batch_size,
        )
        self._start()
        self._unsubscribe = self._subscribe(machine)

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

    def _subscribe(self, machine: Any) -> Callable[[], None]:
        """Subscribe to the machine's events; return what unsubscribes."""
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


class DashboardReporter(_Reporter):
    """Report a synchronous machine without taking its cycle.

    Each observation is enqueued as soon as the state is decided,
    before ``act()`` runs, and the finished cycle replaces that same
    turn. The subscriber enqueues and returns; a daemon thread posts
    batches. Call :meth:`close` after the run to unsubscribe, flush
    the last records, and mark the execution ended, with a short
    timeout so a dead dashboard cannot hold the process.
    """

    _machine_type = Machine

    def close(self, timeout: float = _FLUSH_TIMEOUT) -> bool:
        """Unsubscribe, mark the execution ended, and flush, bounded by ``timeout``.

        Returns:
            Whether everything, including the closing batch, was
            posted in time. A dead dashboard returns ``False``
            instead of holding the caller.
        """
        self._unsubscribe()
        self._queue.mark_closed()
        self._wake()
        deadline = time.monotonic() + timeout
        while not self._close_done():
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)
        return True

    def _subscribe(self, machine: Machine) -> Callable[[], None]:
        """Enqueue every observation and cycle of ``machine``."""
        stop_observing = machine.on_observe(self._enqueue)
        stop_cycling = machine.on_cycle(self._enqueue)

        def unsubscribe() -> None:
            stop_observing()
            stop_cycling()

        return unsubscribe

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

    The async subscriber enqueues and returns; a separate task posts
    batches, with the network call itself in a thread so the event
    loop never waits on the dashboard. Await :meth:`close` after the
    run to unsubscribe, flush the last records, and mark the
    execution ended.
    """

    _machine_type = AsyncMachine

    async def close(self, timeout: float = _FLUSH_TIMEOUT) -> bool:
        """Unsubscribe, mark the execution ended, and flush, bounded by ``timeout``.

        Returns:
            Whether everything, including the closing batch, was
            posted in time.
        """
        self._unsubscribe()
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

    def _subscribe(self, machine: AsyncMachine) -> Callable[[], None]:
        """Enqueue every observation and cycle of ``machine``."""
        stop_observing = machine.on_observe(self._report)
        stop_cycling = machine.on_cycle(self._report)

        def unsubscribe() -> None:
            stop_observing()
            stop_cycling()

        return unsubscribe

    async def _report(self, event: Cycle | Observation) -> None:
        """Enqueue one event without awaiting the network."""
        self._enqueue(event)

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
