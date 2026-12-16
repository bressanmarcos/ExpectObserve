"""Dashboard server: Python standard library only, memory only.

Executions arrive as batches of observation and cycle envelopes
from a reporter, with the declared shape as a ``MachineSnapshot``
portrait in the first batch when the reporter was given one.
Every envelope carries the reporter's monotonic event sequence,
``eseq``, and the server applies a batch in that order however
the reporter batched it. An observation becomes the provisional
current state, lit before the action finishes; the cycle that
follows it in event order reconciles and clears it. Provisional
state touches neither the cycle history nor the derived edges
and last transition, which come from consecutive cycles alone.

The server keeps a bounded number of executions and cycles,
derives dynamic edges from the observed flow, and serves one
page that lists executions, draws the declared graph, or only
the observed one when no snapshot was reported, with the latest
observed state, the previous state, and the last transition
lit, and shows the current cycle. It listens on localhost by
default: state and check names come from the watched
application and say more than an open network should hear.
"""

import json
import threading
import time
import urllib.parse
from collections import deque
from dataclasses import dataclass, field
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Any

_MAX_BODY = 5_000_000
"""Largest accepted batch body, in bytes."""

_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/assets/index.css": ("index.css", "text/css; charset=utf-8"),
    "/assets/index.js": ("index.js", "text/javascript; charset=utf-8"),
    "/assets/cytoscape.min.js": (
        "cytoscape.min.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/cytoscape.LICENSE.txt": (
        "cytoscape.LICENSE.txt",
        "text/plain; charset=utf-8",
    ),
}
"""Page files by URL: each asset keeps its own extension on disk."""


@lru_cache(maxsize=len(_ASSETS))
def _asset_bytes(name: str) -> bytes:
    """Read one page asset from the installed package, once."""
    return (files("expect_observe_dashboard") / "assets" / name).read_bytes()


@dataclass
class _Run:
    """One execution as the server holds it."""

    run_id: str
    machine: str
    snapshot: dict[str, Any] | None = None
    cycles: deque[dict[str, Any]] = field(default_factory=deque)
    started_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    closed: bool = False
    dropped: int = 0
    dropped_observations: int = 0
    last_seq: int = 0
    last_eseq: int = 0
    provisional: dict[str, Any] | None = None
    dynamic: dict[tuple[str, str], int] = field(default_factory=dict)
    expected_edges: set[tuple[str, str]] = field(default_factory=set)
    last_transition: dict[str, Any] | None = None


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
        observations = payload.get("observations", [])
        if not isinstance(observations, list):
            raise ValueError("observations must be a list")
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
            dropped_obs = payload.get("dropped_observations", 0)
            if isinstance(dropped_obs, int) and not isinstance(dropped_obs, bool):
                run.dropped_observations = max(run.dropped_observations, dropped_obs)
            accepted = 0
            for kind, envelope in self._in_event_order(cycles, observations):
                if kind == "cycle":
                    if self._accept(run, envelope):
                        accepted += 1
                else:
                    self._accept_observation(run, envelope)
            if payload.get("closed") is True:
                run.closed = True
                # Nothing is acting once the execution ended: a
                # provisional whose cycle was dropped ends here.
                run.provisional = None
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
        """Snapshot, cycles, provisional, transition, dynamic edges."""
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                return None
            detail = self._summary(run)
            detail["snapshot"] = run.snapshot or self._observed_snapshot(run)
            detail["cycles"] = list(run.cycles)
            detail["provisional"] = dict(run.provisional) if run.provisional else None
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
        provisional = run.provisional["observation"] if run.provisional else None
        return {
            "run_id": run.run_id,
            "machine": run.machine,
            "active": not run.closed
            and time.time() - run.updated_at <= self._active_window,
            "closed": run.closed,
            "started_at": run.started_at,
            "updated_at": run.updated_at,
            "cycle_count": len(run.cycles),
            "last_observed": (
                provisional.get("observed") if provisional else latest.get("observed")
            ),
            "provisional": provisional is not None,
            "provisional_kind": provisional.get("kind") if provisional else None,
            "provisional_candidates": (
                list(provisional.get("candidates") or []) if provisional else []
            ),
            "dropped": run.dropped,
            "dropped_observations": run.dropped_observations,
        }

    @staticmethod
    def _in_event_order(
        cycles: list[Any], observations: list[Any]
    ) -> list[tuple[str, Any]]:
        """Merge both lists by ``eseq``, production order restored.

        An envelope without a usable ``eseq`` sorts by its cycle
        ``seq``, then by arrival: reporters that predate
        observations sent cycles alone, already in order.
        """

        def order(item: tuple[int, str, Any]) -> tuple[int, int]:
            index, _kind, envelope = item
            if isinstance(envelope, dict):
                for key in ("eseq", "seq"):
                    value = envelope.get(key)
                    if isinstance(value, int) and not isinstance(value, bool):
                        return (value, index)
            return (0, index)

        tagged = [(i, "cycle", e) for i, e in enumerate(cycles)]
        tagged += [
            (len(cycles) + i, "observation", e) for i, e in enumerate(observations)
        ]
        return [(kind, envelope) for _i, kind, envelope in sorted(tagged, key=order)]

    def _accept_observation(self, run: _Run, envelope: Any) -> bool:
        """Light one observation as the provisional turn.

        Provisional means observed, not yet reconciled by its
        cycle: it sets no cycle, count, edge, or last transition.
        Confirmed, unknown, and ambiguous turns all report: the
        surviving candidates say which, and ``observed`` and
        ``kind`` are derived from them here, never trusted from
        the payload, so an unknown or ambiguous turn invents no
        state to light. The next cycle in event order reconciles
        it. An ``eseq`` at or below the last applied one is a
        replay and changes nothing, which is also what keeps a
        late cycle from clearing a newer observation: clearing
        is by ``eseq``, never cycle number, so ``resume()``
        numbering restarts cannot confuse it.
        """
        if not isinstance(envelope, dict):
            return False
        eseq = envelope.get("eseq")
        observation = envelope.get("observation")
        if not isinstance(eseq, int) or isinstance(eseq, bool):
            return False
        if not isinstance(observation, dict) or eseq <= run.last_eseq:
            return False
        candidates = observation.get("candidates")
        if not isinstance(candidates, list) or not all(
            isinstance(name, str) and name for name in candidates
        ):
            return False
        near_misses = observation.get("near_misses") or []
        if not isinstance(near_misses, list):
            return False
        normalized = dict(observation)
        normalized["candidates"] = list(candidates)
        normalized["near_misses"] = near_misses
        normalized["observed"] = candidates[0] if len(candidates) == 1 else None
        normalized["kind"] = (
            "unknown"
            if not candidates
            else "confirmed"
            if len(candidates) == 1
            else "ambiguous"
        )
        run.provisional = {**envelope, "observation": normalized}
        run.last_eseq = eseq
        return True

    def _accept(self, run: _Run, envelope: Any) -> bool:
        """Append one envelope, deriving edges from the flow."""
        if not isinstance(envelope, dict):
            return False
        seq = envelope.get("seq")
        cycle = envelope.get("cycle")
        if not isinstance(seq, int) or isinstance(seq, bool):
            return False
        if not isinstance(cycle, dict) or seq <= run.last_seq:
            return False
        eseq = envelope.get("eseq")
        if not isinstance(eseq, int) or isinstance(eseq, bool):
            eseq = seq
        previous = run.cycles[-1] if run.cycles else None
        run.cycles.append(envelope)
        if previous is not None and seq == run.last_seq + 1:
            source = previous["cycle"].get("observed")
            target = cycle.get("observed")
            if isinstance(source, str) and isinstance(target, str) and source != target:
                # Kept apart from the bounded cycles, so the page
                # can still light the last move after older cycles
                # fall off. A dropped cycle breaks the chain: the
                # direct move was never observed.
                run.last_transition = {
                    "source": source,
                    "target": target,
                    "seq": seq,
                }
            self._derive(run, previous["cycle"], cycle)
        run.last_seq = seq
        run.last_eseq = max(run.last_eseq, eseq)
        if run.provisional is not None and run.provisional["eseq"] < eseq:
            # This cycle is the one the observation preceded, or a
            # later one whose observation was dropped: either way
            # the provisional state is reconciled by a real cycle.
            # A provisional newer than this cycle is the next
            # turn already acting, and stays.
            run.provisional = None
        return True

    def _derive(
        self, run: _Run, previous: dict[str, Any], cycle: dict[str, Any]
    ) -> None:
        """Record expected and dynamic edges between two cycles.

        An expectation names declared intent, so its edges join the
        declared set, as in the library diagrams. An observed move
        outside the declared transitions, outside the wildcard
        permission, and not crossing priority is dynamic, with a
        count, exactly the library rule.
        """
        source = previous.get("observed")
        outcome = previous.get("outcome")
        if isinstance(source, str) and isinstance(outcome, str):
            if outcome.startswith("expect:"):
                for target in outcome.removeprefix("expect:").split(","):
                    if target:
                        run.expected_edges.add((source, target))
            elif outcome == "stay":
                run.expected_edges.add((source, source))
        target = cycle.get("observed")
        if not isinstance(source, str) or not isinstance(target, str):
            return
        if source == target or (source, target) in run.expected_edges:
            return
        if run.snapshot is None:
            # Cycles only, no declared shape: every observed move
            # the previous outcome did not expect is dynamic, and
            # the graph is whatever observation reached.
            key = (source, target)
            run.dynamic[key] = run.dynamic.get(key, 0) + 1
            return
        states = {
            state.get("name"): state
            for state in run.snapshot.get("states", [])
            if isinstance(state, dict)
        }
        origin = states.get(source)
        if origin is None or target not in states:
            return
        declared = {
            (edge.get("source"), edge.get("target"))
            for edge in run.snapshot.get("transitions", [])
            if isinstance(edge, dict)
        }
        if (source, target) in declared or (source, "*") in declared:
            return
        if origin.get("priority", 0) != states[target].get("priority", 0):
            return
        key = (source, target)
        run.dynamic[key] = run.dynamic.get(key, 0) + 1

    def _observed_snapshot(self, run: _Run) -> dict[str, Any]:
        """Graph portrait derived from cycles alone, no snapshot.

        States are the names evidence, candidates, expectation,
        and observation actually reached, in first-seen order,
        with the checks evidence named. Transitions are the
        expected edges outcomes declared; every other observed
        move already reads as dynamic. Labels, priorities, final
        marks, and a configured near-miss sensitivity are exactly
        what reporting ``machine.snapshot()`` adds.
        """
        states: dict[str, dict[str, Any]] = {}

        def note(name: Any, checks: Any = ()) -> None:
            if not isinstance(name, str) or not name:
                return
            state = states.setdefault(
                name,
                {
                    "name": name,
                    "label": "",
                    "checks": [],
                    "priority": 0,
                    "final": False,
                    "handoff": False,
                },
            )
            for check in checks if isinstance(checks, dict) else ():
                if check not in state["checks"]:
                    state["checks"].append(check)

        portraits = [envelope.get("cycle") or {} for envelope in run.cycles]
        if run.provisional is not None:
            # The acting state belongs in the observed graph even
            # before its first cycle lands.
            portraits.append(run.provisional.get("observation") or {})
        for cycle in portraits:
            for name, evidence in (cycle.get("evidence") or {}).items():
                note(name, evidence)
            for name in cycle.get("candidates") or ():
                note(name)
            note(cycle.get("observed"))
            for name in cycle.get("expected") or ():
                note(name)
        return {
            "machine": run.machine,
            "mode": None,
            "perpetual": False,
            "near_miss_max_missing": 1,
            "states": list(states.values()),
            "transitions": [
                {"source": source, "target": target, "label": ""}
                for source, target in sorted(run.expected_edges)
                if source in states and target in states
            ],
        }


class _HttpServer(ThreadingHTTPServer):
    """Threading HTTP server carrying the dashboard store."""

    store: DashboardStore


class _Handler(BaseHTTPRequestHandler):
    """HTTP surface: page, assets, run list, detail, batch intake."""

    server_version = "ExpectObserveDashboard/1"

    @property
    def _store(self) -> DashboardStore:
        """The store this server was built with."""
        server = self.server
        assert isinstance(server, _HttpServer)
        return server.store

    def do_GET(self) -> None:
        """Serve the page, its assets, and execution data."""
        path = urllib.parse.urlparse(self.path).path
        asset = _ASSETS.get(path)
        if asset is not None:
            name, content_type = asset
            self._send(200, _asset_bytes(name), content_type)
        elif path == "/healthz":
            self._send_json(200, {"ok": True})
        elif path == "/api/runs":
            self._send_json(200, {"runs": self._store.list_runs()})
        elif path.startswith("/api/runs/"):
            run_id = urllib.parse.unquote(path.removeprefix("/api/runs/"))
            detail = self._store.detail(run_id) if "/" not in run_id else None
            if detail is None:
                self._send_json(404, {"error": "unknown run"})
            else:
                self._send_json(200, detail)
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:
        """Accept one reporter batch for one execution."""
        path = urllib.parse.urlparse(self.path).path
        prefix, suffix = "/api/runs/", "/cycles"
        if not (path.startswith(prefix) and path.endswith(suffix)):
            self._send_json(404, {"error": "not found"})
            return
        run_id = urllib.parse.unquote(path[len(prefix) : -len(suffix)])
        if not run_id or "/" in run_id:
            self._send_json(404, {"error": "unknown run"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > _MAX_BODY:
            self._send_json(413, {"error": "batch too large"})
            return
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("batch must be an object")
            accepted = self._store.ingest(run_id, payload)
        except (ValueError, json.JSONDecodeError) as error:
            self._send_json(400, {"error": str(error)})
            return
        self._send_json(202, {"accepted": accepted})

    def log_message(self, format: str, *args: Any) -> None:
        """Stay quiet: the page is the interface, not the terminal."""

    def _send(self, status: int, body: str | bytes, content_type: str) -> None:
        """Send one response with conservative headers."""
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; "
            "style-src 'self' 'unsafe-inline'; connect-src 'self'; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        """Send one JSON response."""
        self._send(status, json.dumps(payload), "application/json")


class DashboardServer:
    """Embeddable dashboard server on a background thread.

    Args:
        host: Interface to listen on. Localhost by default.
        port: Port to listen on. Zero picks a free port, which
            :attr:`url` then reports.
        store: Execution store. A bounded in-memory one by default.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8765,
        *,
        store: DashboardStore | None = None,
    ) -> None:
        """Bind the server. Call :meth:`start` to serve."""
        self._httpd = _HttpServer((host, port), _Handler)
        self._httpd.daemon_threads = True
        self._httpd.store = store or DashboardStore()
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        """Base URL the page and reporters use."""
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> "DashboardServer":
        """Serve on a background thread and return the server."""
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._httpd.serve_forever,
                name="expect-observe-dashboard",
                daemon=True,
            )
            self._thread.start()
        return self

    def stop(self) -> None:
        """Stop serving and release the port."""
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def serve_forever(self) -> None:
        """Serve in the calling thread until interrupted."""
        try:
            self._httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            self._httpd.server_close()

    def __enter__(self) -> "DashboardServer":
        """Start serving on entry."""
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        """Stop serving on exit."""
        self.stop()


def serve(host: str = "127.0.0.1", port: int = 8765) -> None:
    """Run the dashboard in the calling thread until interrupted.

    Args:
        host: Interface to listen on. Localhost by default.
        port: Port to listen on.
    """
    server = DashboardServer(host, port)
    print(f"ExpectObserve dashboard at {server.url}")
    server.serve_forever()
