"""Bounded in-memory store of reported executions.

The store validates a reporter batch, keeps a bounded number of
executions and cycles, and asks the flow rules for the graph
edges. It does not speak HTTP.
"""

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from expect_observe_dashboard import flow


@dataclass
class _Run:
    """One execution as the store holds it."""

    run_id: str
    machine: str
    snapshot: dict[str, Any] | None = None
    cycles: deque[dict[str, Any]] = field(default_factory=deque)
    started_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    closed: bool = False
    dropped: int = 0
    last_seq: int = 0
    dynamic: dict[tuple[str, str], int] = field(default_factory=dict)
    expected_edges: set[tuple[str, str]] = field(default_factory=set)
    last_transition: dict[str, Any] | None = None
    last_confirmed: dict[str, Any] | None = None


class DashboardStore:
    """Bounded in-memory store of reported executions.

    Args:
        max_runs: Most executions kept. A new execution beyond the
            bound evicts the least recently updated one.
        max_cycles_per_run: Most cycle envelopes kept per execution.
            Older cycles fall off; the graph and the current cycle
            only need the recent end.
        active_window: Seconds without a batch after which an
            execution that never closed reads as ended.
    """

    def __init__(
        self,
        *,
        max_runs: int = 50,
        max_cycles_per_run: int = 1000,
        active_window: float = 10.0,
    ) -> None:
        """Create an empty store with the given bounds."""
        if max_runs < 1:
            raise ValueError("max_runs must be at least 1")
        if max_cycles_per_run < 1:
            raise ValueError("max_cycles_per_run must be at least 1")
        if active_window <= 0:
            raise ValueError("active_window must be positive")
        self._max_runs = max_runs
        self._max_cycles = max_cycles_per_run
        self._active_window = active_window
        self._runs: dict[str, _Run] = {}
        self._lock = threading.Lock()

    def ingest(self, run_id: str, payload: dict[str, Any]) -> int:
        """Accept one reporter batch. Returns cycles accepted.

        Raises:
            ValueError: If the payload shape is not a batch.
        """
        cycles = payload.get("cycles", [])
        if not isinstance(cycles, list):
            raise ValueError("cycles must be a list")
        snapshot = payload.get("snapshot")
        if snapshot is not None and not isinstance(snapshot, dict):
            raise ValueError("snapshot must be an object or null")
        machine = payload.get("machine")
        if not isinstance(machine, str) or not machine:
            raise ValueError("machine must be a non-empty string")
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                run = _Run(run_id=run_id, machine=machine)
                run.cycles = deque(maxlen=self._max_cycles)
                self._runs[run_id] = run
                self._evict()
            run.machine = machine
            if snapshot is not None:
                run.snapshot = snapshot
            dropped = payload.get("dropped", 0)
            if isinstance(dropped, int) and not isinstance(dropped, bool):
                run.dropped = max(run.dropped, dropped)
            accepted = 0
            for envelope in cycles:
                if flow.accept(run, envelope):
                    accepted += 1
            if payload.get("closed") is True:
                run.closed = True
            elif cycles:
                # A later batch for this run_id continues the job,
                # for example resume() after a handoff pause. The
                # previous reporter closed only its own queue.
                run.closed = False
            run.updated_at = time.time()
            return accepted

    def list_runs(self) -> list[dict[str, Any]]:
        """Summaries of every kept execution, freshest first."""
        with self._lock:
            runs = sorted(
                self._runs.values(), key=lambda run: run.updated_at, reverse=True
            )
            return [self._summary(run) for run in runs]

    def detail(self, run_id: str) -> dict[str, Any] | None:
        """Snapshot, cycles, last transition, and dynamic edges."""
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                return None
            detail = self._summary(run)
            detail["snapshot"] = run.snapshot or flow.observed_snapshot(run)
            detail["cycles"] = list(run.cycles)
            detail["last_transition"] = (
                dict(run.last_transition) if run.last_transition else None
            )
            detail["dynamic_edges"] = [
                {"source": source, "target": target, "count": count}
                for (source, target), count in sorted(run.dynamic.items())
            ]
            return detail

    def _evict(self) -> None:
        """Drop least recently updated executions beyond the bound."""
        while len(self._runs) > self._max_runs:
            oldest = min(self._runs.values(), key=lambda run: run.updated_at)
            del self._runs[oldest.run_id]

    def _summary(self, run: _Run) -> dict[str, Any]:
        """One execution summary as the page lists it."""
        latest = run.cycles[-1]["cycle"] if run.cycles else {}
        observed, label = flow.last_label(run.cycles)
        return {
            "run_id": run.run_id,
            "machine": run.machine,
            "active": not run.closed
            and (
                latest.get("phase") == "observed"
                or time.time() - run.updated_at <= self._active_window
            ),
            "closed": run.closed,
            "started_at": run.started_at,
            "updated_at": run.updated_at,
            "cycle_count": len(run.cycles),
            "last_observed": observed,
            "last_label": label,
            "dropped": run.dropped,
        }
