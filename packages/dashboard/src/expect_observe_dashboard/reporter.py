"""Non-blocking reporters for the dashboard.

A reporter is an ``on_cycle`` callback, and its ``on_observe``
method is the matching ``on_observe`` callback. Both only
enqueue. Network work happens on a separate thread for a
synchronous machine, or in a separate task for an asynchronous
machine, so a slow or missing dashboard never takes time from
the machine being watched and never raises into its run.

Observations and cycles share one queue and one monotonic event
sequence, so the server applies them in the order the machine
produced them however they batch: an observation lights the
current state before ``act()`` finishes, and its cycle, arriving
later in event order, reconciles it.

A reporter never receives the machine. It receives the declared
shape as data, a ``MachineSnapshot`` from ``machine.snapshot()``,
sent with the first batch so the page can draw states and edges
never visited, or no snapshot at all, in which case the page
draws only what observation reaches. The core knows nothing of
this package, and this package knows no machine: observations,
cycles, and a snapshot are the whole coupling.
"""

import asyncio
import json
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections import deque
from dataclasses import asdict
from typing import Any, NamedTuple

from expect_observe import Cycle, MachineSnapshot, Observation

Sender = Any
"""Callable posting one JSON payload to one URL with one timeout."""

_CYCLE = "cycle"
_OBSERVATION = "observation"
"""Event kinds in the shared queue, named as the payload names them."""


class _Event(NamedTuple):
    """One queued observation or cycle, in production order.

    ``eseq`` orders every event of the run, observations and
    cycles alike, and never restarts, so ``resume()`` stretches
    reconcile by it while cycle numbers restart. ``seq`` counts
    cycles alone, which is what makes a dropped cycle visible as
    a gap in the chain the server derives transitions from.
    """

    kind: str
    eseq: int
    seq: int | None
    ts: float
    value: Cycle | Observation


def _observation_payload(value: Cycle | Observation) -> dict[str, Any]:
    """One observation as JSON data, derived reading included.

    ``observed`` and ``kind`` are derived from the candidates,
    not fields: send the reading beside the fact it reads, so
    the page never has to recount to know the turn.
    """
    assert isinstance(value, Observation)  # observation events only
    return {**asdict(value), "observed": value.observed, "kind": value.kind}


def _post_json(url: str, payload: dict[str, Any], timeout: float) -> None:
    """Post one JSON payload, raising on transport or HTTP failure."""
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        response.read()


class _ReporterBase:
    """Queue, envelope, and batch bookkeeping shared by reporters."""

    def __init__(
        self,
        snapshot: MachineSnapshot | str | None = None,
        url: str = "http://127.0.0.1:8765",
        *,
        run_id: str | None = None,
        queue_size: int = 1000,
        batch_size: int = 50,
        timeout: float = 2.0,
        _sender: Sender | None = None,
    ) -> None:
        """Create a reporter for one execution.

        The reporter receives data, never the machine:
        ``DashboardReporter(machine.snapshot(), url)`` sends the
        declared shape with the first batch, so the page draws
        states and edges never visited, with labels, priorities,
        and the near-miss sensitivity the machine was configured
        with. ``DashboardReporter(url)``, or no argument for the
        default local server, reports cycles only: the page then
        draws the states and moves observation actually reached,
        and near misses use the default sensitivity.

        Args:
            snapshot: Declared shape from ``machine.snapshot()``,
                a dashboard URL as shorthand for ``url`` with no
                snapshot, or ``None`` for cycles only.
            url: Base URL of the dashboard server.
            run_id: Identity of this job on the dashboard. Generated
                when omitted. Reuse the reporter, and therefore the
                identity, across ``resume()`` stretches of one job.
            queue_size: Most events, observations and cycles
                together, held waiting to be posted. When the
                queue is full the oldest event is dropped and
                counted in :attr:`dropped` for a cycle or
                :attr:`dropped_observations` for an observation.
            batch_size: Most events posted in one request.
            timeout: Seconds one post may take before it is dropped.
            _sender: Transport override used by tests.

        Raises:
            TypeError: If ``snapshot`` is neither a
                ``MachineSnapshot``, a URL string, nor ``None``:
                the machine itself is not accepted, pass
                ``machine.snapshot()``.
            ValueError: If the URL is given twice, is not http or
                https, or a bound is not positive.
        """
        if isinstance(snapshot, str):
            if url != "http://127.0.0.1:8765":
                raise ValueError("dashboard url given twice")
            url, snapshot = snapshot, None
        elif snapshot is not None and not isinstance(snapshot, MachineSnapshot):
            raise TypeError(
                "snapshot must be a MachineSnapshot from "
                "machine.snapshot(), a dashboard url, or None"
            )
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("dashboard url must be an http or https URL")
        if queue_size < 1:
            raise ValueError("queue_size must be at least 1")
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self._machine_name: str | None = (
            snapshot.machine if snapshot is not None else None
        )
        # Plain JSON data, copied: the reporter holds the portrait,
        # not the value the caller could still be holding.
        self._snapshot: dict[str, Any] | None = (
            json.loads(json.dumps(asdict(snapshot))) if snapshot is not None else None
        )
        self._url = url.rstrip("/")
        self._run_id = run_id or uuid.uuid4().hex
        self._queue_size = queue_size
        self._batch_size = batch_size
        self._timeout = timeout
        self._sender = _sender or _post_json
        self._queue: deque[_Event] = deque()
        self._lock = threading.Lock()
        self._seq = 0
        self._eseq = 0
        self._dropped = 0
        self._dropped_observations = 0
        self._sent = 0
        self._sent_observations = 0
        self._closed = False
        self._ever_enqueued = False
        self._snapshot_sent = False
        self._close_sent = False
        self._in_flight = False

    @property
    def run_id(self) -> str:
        """Identity of this job on the dashboard."""
        return self._run_id

    @property
    def dropped(self) -> int:
        """Cycles lost to a full queue or a failed post."""
        with self._lock:
            return self._dropped

    @property
    def dropped_observations(self) -> int:
        """Observations lost to a full queue or a failed post.

        Counted apart from :attr:`dropped`: a lost observation
        only means the page lit the state at its cycle instead of
        before the action, while a lost cycle breaks the chain
        transitions are derived from.
        """
        with self._lock:
            return self._dropped_observations

    @property
    def sent(self) -> int:
        """Cycles the dashboard accepted."""
        with self._lock:
            return self._sent

    @property
    def sent_observations(self) -> int:
        """Observations the dashboard accepted."""
        with self._lock:
            return self._sent_observations

    @property
    def _endpoint(self) -> str:
        """URL batches for this run are posted to."""
        quoted = urllib.parse.quote(self._run_id, safe="")
        return f"{self._url}/api/runs/{quoted}/cycles"

    def _enqueue_cycle(self, cycle: Cycle) -> None:
        """Queue one cycle. Never raises and never waits on network."""
        self._enqueue(_CYCLE, cycle)

    def _enqueue_observation(self, observation: Observation) -> None:
        """Queue one observation, same terms as a cycle."""
        self._enqueue(_OBSERVATION, observation)

    def _enqueue(self, kind: str, value: Cycle | Observation) -> None:
        """Queue one event under the next event sequence number."""
        try:
            with self._lock:
                if self._machine_name is None:
                    self._machine_name = value.machine
                self._eseq += 1
                seq = None
                if kind == _CYCLE:
                    self._seq += 1
                    seq = self._seq
                if self._closed:
                    self._count_drop(kind)
                    return
                while len(self._queue) >= self._queue_size:
                    self._count_drop(self._queue.popleft().kind)
                self._queue.append(_Event(kind, self._eseq, seq, time.time(), value))
                self._ever_enqueued = True
        except Exception:
            # Observation must not end the observed run. The queue is
            # plain memory, so this is a belt over the braces.
            return

    def _count_drop(self, kind: str) -> None:
        """Count one lost event under its own kind. Lock held."""
        if kind == _CYCLE:
            self._dropped += 1
        else:
            self._dropped_observations += 1

    def _take_batch(self) -> tuple[list[_Event], bool]:
        """Remove one batch and report whether it closes the run."""
        with self._lock:
            batch = []
            while self._queue and len(batch) < self._batch_size:
                batch.append(self._queue.popleft())
            closing = self._closed and not self._queue
            if batch or closing:
                self._in_flight = True
            return batch, closing

    def _payload(self, batch: list[_Event], closing: bool) -> dict[str, Any]:
        """Build the JSON payload for one batch.

        Cycles and observations travel in separate lists, each
        entry carrying its ``eseq``: the server merges the lists
        by ``eseq`` and applies events in production order,
        whatever the batch boundaries were.
        """
        with self._lock:
            snapshot = None if self._snapshot_sent else self._snapshot
            dropped = self._dropped
            dropped_observations = self._dropped_observations
        return {
            "run_id": self._run_id,
            "machine": self._machine_name or "unknown",
            "snapshot": snapshot,
            "cycles": [
                {
                    "run_id": self._run_id,
                    "seq": event.seq,
                    "eseq": event.eseq,
                    "ts": event.ts,
                    "cycle": asdict(event.value),
                }
                for event in batch
                if event.kind == _CYCLE
            ],
            "observations": [
                {
                    "run_id": self._run_id,
                    "eseq": event.eseq,
                    "ts": event.ts,
                    "observation": _observation_payload(event.value),
                }
                for event in batch
                if event.kind == _OBSERVATION
            ],
            "dropped": dropped,
            "dropped_observations": dropped_observations,
            "closed": closing,
        }

    def _post_batch(self, batch: list[_Event], closing: bool) -> None:
        """Post one batch, swallowing and counting any failure."""
        if not batch and not closing:
            return
        if closing and not batch:
            with self._lock:
                if not self._ever_enqueued or self._close_sent:
                    self._in_flight = False
                    return
        try:
            self._sender(self._endpoint, self._payload(batch, closing), self._timeout)
        except Exception:
            with self._lock:
                for event in batch:
                    self._count_drop(event.kind)
        else:
            with self._lock:
                self._snapshot_sent = True
                self._sent += sum(1 for e in batch if e.kind == _CYCLE)
                self._sent_observations += sum(
                    1 for e in batch if e.kind == _OBSERVATION
                )
                if closing:
                    self._close_sent = True
        finally:
            with self._lock:
                self._in_flight = False

    def _drained(self) -> bool:
        """Report whether nothing is queued or being posted."""
        with self._lock:
            return not self._queue and not self._in_flight


class DashboardReporter(_ReporterBase):
    """Report a synchronous machine without taking its cycle.

    Pass the reporter itself as ``on_cycle`` and its
    :meth:`on_observe` method as ``on_observe``::

        machine.run(world, ctx, on_cycle=reporter,
                    on_observe=reporter.on_observe)

    Each callback enqueues and returns; a daemon thread posts
    batches. The observation lights the current state on the page
    before ``act()`` finishes, unknown and ambiguous turns show
    with their near misses and tied candidates, and the cycle
    that follows reconciles it. Call :meth:`close` after the run to flush the
    last events and mark the execution ended, with a short
    timeout so a dead dashboard cannot hold the process.
    """

    def __init__(
        self,
        snapshot: MachineSnapshot | str | None = None,
        url: str = "http://127.0.0.1:8765",
        *,
        run_id: str | None = None,
        queue_size: int = 1000,
        batch_size: int = 50,
        timeout: float = 2.0,
        _sender: Sender | None = None,
    ) -> None:
        """Create the reporter and start its posting thread.

        Arguments are the reporter's data and bounds, as in
        :class:`_ReporterBase`: a ``MachineSnapshot`` from
        ``machine.snapshot()`` or a bare URL, never the machine.
        """
        super().__init__(
            snapshot,
            url,
            run_id=run_id,
            queue_size=queue_size,
            batch_size=batch_size,
            timeout=timeout,
            _sender=_sender,
        )
        self._wake = threading.Condition(self._lock)
        self._thread = threading.Thread(
            target=self._work,
            name=f"expect-observe-dashboard-{self._run_id[:8]}",
            daemon=True,
        )
        self._thread.start()

    def __call__(self, cycle: Cycle) -> None:
        """Enqueue one cycle. This is the ``on_cycle`` callback."""
        self.on_cycle(cycle)

    def on_cycle(self, cycle: Cycle) -> None:
        """Enqueue one cycle and return immediately."""
        self._enqueue_cycle(cycle)
        with self._wake:
            self._wake.notify()

    def on_observe(self, observation: Observation) -> None:
        """Enqueue one observation and return immediately.

        This is the ``on_observe`` callback: the page shows the
        observed state, marked as observed, while the action
        runs, and unknown and ambiguous turns with their near
        misses and tied candidates, no state invented.
        """
        self._enqueue_observation(observation)
        with self._wake:
            self._wake.notify()

    def flush(self, timeout: float = 2.0) -> bool:
        """Wait until queued events are posted or ``timeout`` passes.

        Returns:
            Whether the queue drained in time.
        """
        deadline = time.monotonic() + timeout
        while not self._drained():
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)
        return True

    def close(self, timeout: float = 2.0) -> bool:
        """Mark the execution ended and flush, bounded by ``timeout``.

        Returns:
            Whether everything, including the closing batch, was
            posted in time. A dead dashboard returns ``False``
            instead of holding the caller.
        """
        with self._wake:
            self._closed = True
            self._wake.notify()
        deadline = time.monotonic() + timeout
        while True:
            with self._lock:
                done = self._close_sent or not self._ever_enqueued
            if done and self._drained():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)

    def _work(self) -> None:
        """Post batches until the run is closed and drained."""
        while True:
            with self._wake:
                while not self._queue and not self._closed:
                    self._wake.wait()
                if self._closed and not self._queue and self._close_sent:
                    return
                if self._closed and not self._ever_enqueued:
                    return
            batch, closing = self._take_batch()
            if not batch and not closing:
                continue
            self._post_batch(batch, closing)
            if closing:
                return


class AsyncDashboardReporter(_ReporterBase):
    """Report an asynchronous machine without taking its cycle.

    Pass the reporter itself as ``on_cycle`` and its
    :meth:`on_observe` method as ``on_observe``::

        await machine.run(world, ctx, on_cycle=reporter,
                          on_observe=reporter.on_observe)

    Each async callback enqueues and returns; a separate task
    posts batches, with the network call itself in a thread so
    the event loop never waits on the dashboard. Await
    :meth:`close` after the run to flush the last events and mark
    the execution ended.
    """

    _task: asyncio.Task[None] | None = None
    _wake_event: asyncio.Event | None = None

    async def __call__(self, cycle: Cycle) -> None:
        """Enqueue one cycle. This is the ``on_cycle`` callback."""
        await self.on_cycle(cycle)

    async def on_cycle(self, cycle: Cycle) -> None:
        """Enqueue one cycle and return without awaiting network."""
        self._enqueue_cycle(cycle)
        self._ensure_task()
        if self._wake_event is not None:
            self._wake_event.set()

    async def on_observe(self, observation: Observation) -> None:
        """Enqueue one observation, the ``on_observe`` callback."""
        self._enqueue_observation(observation)
        self._ensure_task()
        if self._wake_event is not None:
            self._wake_event.set()

    async def flush(self, timeout: float = 2.0) -> bool:
        """Wait until queued events are posted or ``timeout`` passes.

        Returns:
            Whether the queue drained in time.
        """
        deadline = asyncio.get_running_loop().time() + timeout
        while not self._drained():
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(0.005)
        return True

    async def close(self, timeout: float = 2.0) -> bool:
        """Mark the execution ended and flush, bounded by ``timeout``.

        Returns:
            Whether everything, including the closing batch, was
            posted in time.
        """
        with self._lock:
            self._closed = True
            ever = self._ever_enqueued
        if not ever:
            return True
        self._ensure_task()
        if self._wake_event is not None:
            self._wake_event.set()
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            with self._lock:
                done = self._close_sent
            if done and self._drained():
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
        pending task behind when the loop ends. A later event, for
        example after ``resume()``, starts a fresh task.
        """
        while True:
            with self._lock:
                has_work = bool(self._queue) or self._closed
            if not has_work:
                assert self._wake_event is not None
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=0.5)
                except TimeoutError:
                    return
                self._wake_event.clear()
                continue
            batch, closing = self._take_batch()
            if not batch and not closing:
                continue
            await asyncio.to_thread(self._post_batch, batch, closing)
            if closing:
                return
