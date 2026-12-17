"""Bounded queue and batch payloads for one dashboard execution.

The queue assigns the page sequence, replaces an open observation
when the finished cycle arrives, and drops the oldest record when
it is full. It does not post. The reporter posts the payload this
queue builds.
"""

import json
import threading
import time
import uuid
from collections import deque
from dataclasses import asdict
from typing import Any

from expect_observe import MachineSnapshot
from expect_observe_dashboard.records import Record


class ReportQueue:
    """Sequence, drop, and batch one execution's records."""

    def __init__(
        self,
        snapshot: MachineSnapshot | None,
        *,
        run_id: str | None,
        queue_size: int,
        batch_size: int,
        seq: int = 0,
    ) -> None:
        """Create an empty queue for one execution.

        ``seq`` is the last sequence already reported for this
        ``run_id``. Zero starts a new execution. A resumed job
        passes the previous queue's sequence so the next record
        is the next number, not another 1.
        """
        if seq < 0:
            raise ValueError("seq must be zero or positive")
        self.run_id = run_id or uuid.uuid4().hex
        self._queue_size = queue_size
        self._batch_size = batch_size
        self._machine_name = snapshot.machine if snapshot is not None else None
        self._snapshot: dict[str, Any] | None = (
            json.loads(json.dumps(asdict(snapshot))) if snapshot is not None else None
        )
        self._queue: deque[tuple[int, float, Record]] = deque()
        self._lock = threading.RLock()
        self._seq = seq
        self._open_seq: int | None = None
        self._dropped = 0
        self._sent = 0
        self._closed = False
        self._ever_enqueued = False
        self._snapshot_sent = False
        self._close_sent = False
        self._in_flight = False

    @property
    def lock(self) -> threading.RLock:
        """Lock shared with the worker that waits for records."""
        return self._lock

    @property
    def seq(self) -> int:
        """Last sequence number assigned. The next record adds one."""
        with self._lock:
            return self._seq

    @property
    def dropped(self) -> int:
        """Records lost to a full queue or a failed post."""
        with self._lock:
            return self._dropped

    @property
    def sent(self) -> int:
        """Records the dashboard accepted."""
        with self._lock:
            return self._sent

    @property
    def closed(self) -> bool:
        """Whether close was requested."""
        with self._lock:
            return self._closed

    @property
    def ever_enqueued(self) -> bool:
        """Whether any record was queued."""
        with self._lock:
            return self._ever_enqueued

    @property
    def close_sent(self) -> bool:
        """Whether the closing batch was accepted."""
        with self._lock:
            return self._close_sent

    def enqueue(self, record: Record, *, complete: bool) -> None:
        """Queue one record. Never raises and never waits on network."""
        try:
            with self._lock:
                machine = record.get("machine")
                if self._machine_name is None and isinstance(machine, str):
                    self._machine_name = machine
                if complete and self._open_seq is not None:
                    seq = self._open_seq
                    self._open_seq = None
                else:
                    self._seq += 1
                    seq = self._seq
                    self._open_seq = None if complete else seq
                if self._closed:
                    self._dropped += 1
                    return
                while len(self._queue) >= self._queue_size:
                    self._queue.popleft()
                    self._dropped += 1
                self._queue.append((seq, time.time(), record))
                self._ever_enqueued = True
        except Exception:
            return

    def mark_closed(self) -> None:
        """Stop accepting records and let the worker close the run."""
        with self._lock:
            self._closed = True

    def has_records(self) -> bool:
        """Whether any record is waiting to be posted."""
        with self._lock:
            return bool(self._queue)

    def take_batch(self) -> tuple[list[tuple[int, float, Record]], bool]:
        """Remove one batch and report whether it closes the run."""
        with self._lock:
            batch: list[tuple[int, float, Record]] = []
            while self._queue and len(batch) < self._batch_size:
                batch.append(self._queue.popleft())
            closing = self._closed and not self._queue
            if batch or closing:
                self._in_flight = True
            return batch, closing

    def payload(
        self, batch: list[tuple[int, float, Record]], closing: bool
    ) -> dict[str, Any]:
        """Build the JSON payload for one batch."""
        with self._lock:
            snapshot = None if self._snapshot_sent else self._snapshot
            dropped = self._dropped
            machine = self._machine_name or "unknown"
        return {
            "run_id": self.run_id,
            "machine": machine,
            "snapshot": snapshot,
            "cycles": [
                {
                    "run_id": self.run_id,
                    "seq": seq,
                    "ts": ts,
                    "cycle": record,
                }
                for seq, ts, record in batch
            ],
            "dropped": dropped,
            "closed": closing,
        }

    def should_skip_close(
        self, batch: list[tuple[int, float, Record]], closing: bool
    ) -> bool:
        """Skip a closing post when nothing was ever queued."""
        if batch or not closing:
            return False
        with self._lock:
            skip = not self._ever_enqueued or self._close_sent
            if skip:
                self._in_flight = False
            return skip

    def note_success(
        self, batch: list[tuple[int, float, Record]], closing: bool
    ) -> None:
        """Count an accepted batch and remember a sent snapshot."""
        with self._lock:
            self._snapshot_sent = True
            self._sent += len(batch)
            if closing:
                self._close_sent = True

    def note_failure(self, batch: list[tuple[int, float, Record]]) -> None:
        """Count a failed batch as dropped."""
        with self._lock:
            self._dropped += len(batch)

    def finish_post(self) -> None:
        """Mark the in-flight post finished."""
        with self._lock:
            self._in_flight = False

    def drained(self) -> bool:
        """Report whether nothing is queued or being posted."""
        with self._lock:
            return not self._queue and not self._in_flight
