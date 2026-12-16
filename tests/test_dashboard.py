"""Dashboard: reporter never takes the cycle, server lists runs."""

import asyncio
import json
import threading
import time
import urllib.error
import urllib.request
from importlib.resources import files
from typing import Any, cast

import pytest

from expect_observe import (
    AsyncMachine,
    AsyncState,
    Cycle,
    Expect,
    Finished,
    Machine,
    State,
)
from expect_observe_dashboard import (
    AsyncDashboardReporter,
    DashboardReporter,
    DashboardServer,
    DashboardStore,
)


class Form(State):
    name = "form"
    label = "Form"
    checks = ("form shown",)
    transitions = {"sent": "submit"}

    def detect(self, world):
        return {"form shown": world["stage"] == "form"}

    def act(self, world, ctx):
        world["stage"] = "sent"
        return Expect("sent")


class Sent(State):
    name = "sent"
    final = True

    def detect(self, world):
        return world["stage"] == "sent"


def make_machine() -> Machine:
    return Machine("demo", states=[Form(), Sent()], near_miss_max_missing=2)


def make_cycle(observed: str = "form", outcome: str | None = "expect:sent") -> Cycle:
    return Cycle(
        machine="demo",
        cycle=1,
        observed=observed,
        candidates=(observed,),
        evidence={"form": {"form shown": True}, "sent": {"sent": False}},
        expected=None,
        outcome=outcome,
        detect_ms={"form": 0.1, "sent": 0.1},
        detector_errors={},
        act_ms=0.1,
    )


def get_json(url: str) -> Any:
    with urllib.request.urlopen(url, timeout=5) as response:
        return json.loads(response.read())


def test_reporter_posts_snapshot_cycles_and_close() -> None:
    with DashboardServer(port=0) as server:
        machine = make_machine()
        reporter = DashboardReporter(machine.snapshot(), server.url)
        result = machine.run({"stage": "form"}, {}, poll=0, on_cycle=reporter)
        assert isinstance(result, Finished)
        assert reporter.close(timeout=5)
        assert reporter.sent == 2
        assert reporter.dropped == 0

        runs = get_json(f"{server.url}/api/runs")["runs"]
        assert len(runs) == 1
        assert runs[0]["run_id"] == reporter.run_id
        assert runs[0]["machine"] == "demo"
        assert runs[0]["active"] is False
        assert runs[0]["closed"] is True
        assert runs[0]["last_observed"] == "sent"
        assert runs[0]["cycle_count"] == 2

        detail = get_json(f"{server.url}/api/runs/{reporter.run_id}")
        assert [c["seq"] for c in detail["cycles"]] == [1, 2]
        assert all(c["run_id"] == reporter.run_id for c in detail["cycles"])
        assert all(c["ts"] > 0 for c in detail["cycles"])
        snapshot = detail["snapshot"]
        assert snapshot["machine"] == "demo"
        assert snapshot["near_miss_max_missing"] == 2
        assert [s["name"] for s in snapshot["states"]] == ["form", "sent"]
        assert snapshot["states"][0]["label"] == "Form"
        assert snapshot["states"][1]["final"] is True
        assert snapshot["transitions"] == [
            {"source": "form", "target": "sent", "label": "submit"}
        ]
        assert detail["dynamic_edges"] == []
        assert detail["last_transition"] == {
            "source": "form",
            "target": "sent",
            "seq": 2,
        }


def test_machine_completes_with_dashboard_dead() -> None:
    machine = make_machine()
    reporter = DashboardReporter(
        machine.snapshot(),
        "http://127.0.0.1:1",
        timeout=0.2,
    )
    started = time.monotonic()
    result = machine.run({"stage": "form"}, {}, poll=0, on_cycle=reporter)
    elapsed = time.monotonic() - started
    assert isinstance(result, Finished)
    assert elapsed < 1.0
    assert reporter.close(timeout=5) is False
    assert reporter.dropped >= 2


def test_callback_returns_while_server_is_slow() -> None:
    release = threading.Event()
    calls: list[str] = []

    def slow_sender(url: str, payload: dict[str, Any], timeout: float) -> None:
        calls.append(url)
        release.wait(timeout=5)

    machine = make_machine()
    reporter = DashboardReporter(_sender=slow_sender)
    started = time.monotonic()
    result = machine.run({"stage": "form"}, {}, poll=0, on_cycle=reporter)
    elapsed = time.monotonic() - started
    assert isinstance(result, Finished)
    assert elapsed < 1.0
    release.set()
    assert reporter.close(timeout=5)
    assert calls


def test_full_queue_drops_oldest_and_counts() -> None:
    release = threading.Event()
    payloads: list[dict[str, Any]] = []

    def blocking_sender(url: str, payload: dict[str, Any], timeout: float) -> None:
        payloads.append(payload)
        release.wait(timeout=5)

    reporter = DashboardReporter(
        queue_size=2,
        batch_size=1,
        _sender=blocking_sender,
    )
    reporter.on_cycle(make_cycle())
    # Wait for the worker to take the first cycle into the post, so
    # the queue itself is what the next cycles contend for.
    deadline = time.monotonic() + 5
    while not payloads and time.monotonic() < deadline:
        time.sleep(0.005)
    assert payloads
    for _ in range(4):
        reporter.on_cycle(make_cycle())
    assert reporter.dropped == 2
    release.set()
    assert reporter.close(timeout=5)
    seqs = [c["seq"] for payload in payloads for c in payload["cycles"]]
    assert seqs == [1, 4, 5]
    assert payloads[-1]["closed"] is True
    assert payloads[-1]["dropped"] == 2


def test_async_reporter_posts_without_blocking() -> None:
    class Loading(AsyncState):
        name = "loading"
        transitions = {"ready": ""}

        async def detect(self, world):
            return world["stage"] == "loading"

        async def act(self, world, ctx):
            world["stage"] = "ready"
            return Expect("ready")

    class Ready(AsyncState):
        name = "ready"
        final = True

        async def detect(self, world):
            return world["stage"] == "ready"

    async def main() -> None:
        with DashboardServer(port=0) as server:
            machine = AsyncMachine("demo", states=[Loading(), Ready()])
            reporter = AsyncDashboardReporter(machine.snapshot(), server.url)
            result = await machine.run(
                {"stage": "loading"}, {}, poll=0, on_cycle=reporter
            )
            assert isinstance(result, Finished)
            assert await reporter.close(timeout=5)
            detail = get_json(f"{server.url}/api/runs/{reporter.run_id}")
            assert [c["cycle"]["observed"] for c in detail["cycles"]] == [
                "loading",
                "ready",
            ]
            assert detail["closed"] is True

    asyncio.run(main())


def test_server_serves_page_and_assets() -> None:
    assets = files("expect_observe_dashboard") / "assets"
    for name in (
        "index.html",
        "index.css",
        "index.js",
        "cytoscape.min.js",
        "cytoscape.LICENSE.txt",
    ):
        assert (assets / name).is_file()
    assert len((assets / "cytoscape.min.js").read_bytes()) > 400_000
    assert "The Cytoscape Consortium" in (assets / "cytoscape.LICENSE.txt").read_text()
    with DashboardServer(port=0) as server:
        with urllib.request.urlopen(server.url, timeout=5) as response:
            page = response.read().decode()
            assert response.headers.get_content_type() == "text/html"
            assert "script-src 'self'" in response.headers["Content-Security-Policy"]
            assert (
                "style-src 'self' 'unsafe-inline'"
                in response.headers["Content-Security-Policy"]
            )
        assert "ExpectObserve dashboard" in page
        assert "/assets/index.css" in page
        assert page.index("/assets/cytoscape.min.js") < page.index("/assets/index.js")
        assert "Cytoscape.js 3.35.1" in page
        assert "Blue: previous state and the last" in page
        assert "/assets/cytoscape.LICENSE.txt" in page
        assert "http://" not in page
        assert "https://" not in page
        with urllib.request.urlopen(
            f"{server.url}/assets/index.css", timeout=5
        ) as response:
            style = response.read().decode()
            assert response.headers.get_content_type() == "text/css"
        assert "#graph" in style
        assert "clamp(15rem, 42vh, 30rem)" in style
        assert ".graph-legend" in style
        assert ".evidence-groups" in style
        assert "flex-wrap: wrap" in style
        assert "justify-content: center" in style
        assert ".evidence-group.observed" in style
        assert ".detector-time" in style
        with urllib.request.urlopen(
            f"{server.url}/assets/index.js", timeout=5
        ) as response:
            script = response.read().decode()
            assert response.headers.get_content_type() == "text/javascript"
        assert "renderRuns" in script
        assert "getJson" in script
        assert "renderGraph" in script
        assert 'name: "breadthfirst"' in script
        assert "orientLeftToRight" in script
        assert "fitGraph" in script
        assert "graph.fit(undefined, 32)" in script
        assert '"priority " + priority' in script
        assert "edge.dynamic" in script
        assert "node.previous" in script
        assert "edge.last-transition" in script
        assert "detail.last_transition" in script
        assert "renderEvidence" in script
        assert "Evidence by state" in script
        assert "detector-time" in script
        assert 'state + ": " + label' not in script
        assert "Near misses" in script
        assert "http://" not in script
        assert "https://" not in script
        with urllib.request.urlopen(
            f"{server.url}/assets/cytoscape.min.js", timeout=5
        ) as response:
            vendor = response.read()
            assert response.headers.get_content_type() == "text/javascript"
        assert len(vendor) > 400_000
        assert b"The Cytoscape Consortium" in vendor
        with urllib.request.urlopen(
            f"{server.url}/assets/cytoscape.LICENSE.txt", timeout=5
        ) as response:
            license_text = response.read().decode()
            assert response.headers.get_content_type() == "text/plain"
        assert "Permission is hereby granted" in license_text
        assert get_json(f"{server.url}/healthz") == {"ok": True}
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            get_json(f"{server.url}/api/runs/nope")
        assert excinfo.value.code == 404


def test_store_marks_active_then_ended_by_silence() -> None:
    store = DashboardStore(active_window=0.05)
    payload = {
        "machine": "demo",
        "snapshot": {"states": [], "transitions": []},
        "cycles": [
            {
                "run_id": "r1",
                "seq": 1,
                "ts": time.time(),
                "cycle": {"observed": "form", "outcome": "none"},
            }
        ],
        "dropped": 0,
        "closed": False,
    }
    assert store.ingest("r1", payload) == 1
    assert store.list_runs()[0]["active"] is True
    time.sleep(0.07)
    assert store.list_runs()[0]["active"] is False


def test_store_derives_dynamic_edges_like_the_library() -> None:
    snapshot = {
        "states": [
            {"name": "a", "priority": 0},
            {"name": "b", "priority": 0},
            {"name": "c", "priority": 0},
            {"name": "d", "priority": 1},
        ],
        "transitions": [
            {"source": "a", "target": "b", "label": ""},
            {"source": "c", "target": "*", "label": "close"},
        ],
    }

    def envelope(seq: int, observed: str, outcome: str | None) -> dict[str, Any]:
        return {
            "run_id": "r1",
            "seq": seq,
            "ts": time.time(),
            "cycle": {"observed": observed, "outcome": outcome},
        }

    store = DashboardStore()
    store.ingest(
        "r1",
        {
            "machine": "demo",
            "snapshot": snapshot,
            "cycles": [
                envelope(1, "a", "none"),
                envelope(2, "b", "none"),  # declared
                envelope(3, "c", "none"),  # dynamic
                envelope(4, "a", "none"),  # wildcard permission
                envelope(5, "d", "none"),  # crossing priority
                envelope(6, "b", "none"),  # crossing back
                envelope(7, "c", "expect:a"),  # dynamic again
                envelope(8, "a", None),  # expected, and wildcard
            ],
            "dropped": 0,
            "closed": True,
        },
    )
    detail = store.detail("r1")
    assert detail is not None
    assert detail["dynamic_edges"] == [{"source": "b", "target": "c", "count": 2}]


def test_store_tracks_last_transition_apart_from_bounded_cycles() -> None:
    store = DashboardStore(max_cycles_per_run=2)

    def envelope(seq: int, observed: str | None) -> dict[str, Any]:
        return {
            "run_id": "r1",
            "seq": seq,
            "ts": time.time(),
            "cycle": {"observed": observed, "outcome": "none"},
        }

    store.ingest(
        "r1",
        {
            "machine": "demo",
            "snapshot": None,
            "cycles": [
                envelope(1, "a"),
                envelope(2, "b"),  # last transition, then cycles fall off
                envelope(3, "b"),  # staying is not a transition
                envelope(4, None),  # unknown keeps the last move
                envelope(6, "c"),  # dropped seq: direct move unobserved
            ],
            "dropped": 1,
            "closed": True,
        },
    )
    detail = store.detail("r1")
    assert detail is not None
    assert [c["seq"] for c in detail["cycles"]] == [4, 6]
    assert detail["last_transition"] == {
        "source": "a",
        "target": "b",
        "seq": 2,
    }


def test_store_bounds_runs_and_cycles() -> None:
    store = DashboardStore(max_runs=2, max_cycles_per_run=2)
    for index in range(3):
        store.ingest(
            f"r{index}",
            {
                "machine": "demo",
                "snapshot": None,
                "cycles": [
                    {
                        "run_id": f"r{index}",
                        "seq": seq,
                        "ts": time.time(),
                        "cycle": {"observed": "a", "outcome": None},
                    }
                    for seq in (1, 2, 3)
                ],
                "dropped": 0,
                "closed": True,
            },
        )
        time.sleep(0.001)
    runs = store.list_runs()
    assert [run["run_id"] for run in runs] == ["r2", "r1"]
    assert runs[0]["cycle_count"] == 2


def test_url_only_reporter_draws_observed_graph() -> None:
    with DashboardServer(port=0) as server:
        machine = make_machine()
        reporter = DashboardReporter(server.url)
        result = machine.run({"stage": "form"}, {}, poll=0, on_cycle=reporter)
        assert isinstance(result, Finished)
        assert reporter.close(timeout=5)
        detail = get_json(f"{server.url}/api/runs/{reporter.run_id}")
        assert detail["machine"] == "demo"
        snapshot = detail["snapshot"]
        assert [s["name"] for s in snapshot["states"]] == ["form", "sent"]
        assert snapshot["transitions"] == [
            {"source": "form", "target": "sent", "label": ""}
        ]
        assert snapshot["near_miss_max_missing"] == 1
        assert detail["dynamic_edges"] == []


def test_store_without_snapshot_derives_dynamic_from_observed() -> None:
    store = DashboardStore()
    store.ingest(
        "r1",
        {
            "machine": "demo",
            "snapshot": None,
            "cycles": [
                {
                    "run_id": "r1",
                    "seq": seq,
                    "ts": time.time(),
                    "cycle": {
                        "observed": observed,
                        "outcome": outcome,
                        "evidence": {observed: {observed: True}},
                        "candidates": [observed],
                        "expected": None,
                    },
                }
                for seq, observed, outcome in [
                    (1, "a", "expect:b"),
                    (2, "b", "none"),
                    (3, "c", None),
                ]
            ],
            "dropped": 0,
            "closed": True,
        },
    )
    detail = store.detail("r1")
    assert detail is not None
    assert detail["dynamic_edges"] == [{"source": "b", "target": "c", "count": 1}]
    assert [s["name"] for s in detail["snapshot"]["states"]] == ["a", "b", "c"]


def test_reporter_rejects_bad_configuration() -> None:
    with pytest.raises(ValueError, match="http"):
        DashboardReporter("ftp://example.invalid")
    with pytest.raises(ValueError, match="queue_size"):
        DashboardReporter(queue_size=0)
    with pytest.raises(TypeError, match="MachineSnapshot"):
        DashboardReporter(cast("Any", make_machine()))
    with pytest.raises(ValueError, match="twice"):
        DashboardReporter("http://127.0.0.1:1", "http://127.0.0.1:2")
