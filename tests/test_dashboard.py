"""Dashboard: reporter never takes the cycle, server lists runs."""

import asyncio
import json
import threading
import time
import urllib.error
import urllib.request
from typing import Any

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
    return Machine("demo", states=[Form(), Sent()])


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
        reporter = DashboardReporter(machine, server.url)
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
        assert [s["name"] for s in snapshot["states"]] == ["form", "sent"]
        assert snapshot["declared_edges"] == [{"source": "form", "target": "sent"}]
        assert detail["dynamic_edges"] == []


def test_machine_completes_with_dashboard_dead() -> None:
    machine = make_machine()
    reporter = DashboardReporter(
        machine,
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
    reporter = DashboardReporter(machine, _sender=slow_sender)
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
        make_machine(),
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
            reporter = AsyncDashboardReporter(machine, server.url)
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
    with DashboardServer(port=0) as server:
        with urllib.request.urlopen(server.url, timeout=5) as response:
            page = response.read().decode()
            assert response.headers["Content-Security-Policy"] == "default-src 'self'"
        assert "ExpectObserve dashboard" in page
        assert "/assets/dashboard.js" in page
        with urllib.request.urlopen(
            f"{server.url}/assets/dashboard.js", timeout=5
        ) as response:
            script = response.read().decode()
        assert "renderGraph" in script
        assert "Near misses" in script
        assert get_json(f"{server.url}/healthz") == {"ok": True}
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            get_json(f"{server.url}/api/runs/nope")
        assert excinfo.value.code == 404


def test_store_marks_active_then_ended_by_silence() -> None:
    store = DashboardStore(active_window=0.05)
    payload = {
        "machine": "demo",
        "snapshot": {"states": [], "declared_edges": []},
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
            {"name": "a", "transitions": {"b": ""}, "priority": 0},
            {"name": "b", "transitions": {}, "priority": 0},
            {"name": "c", "transitions": {"*": "close"}, "priority": 0},
            {"name": "d", "transitions": {}, "priority": 1},
        ],
        "declared_edges": [{"source": "a", "target": "b"}],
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


def test_reporter_rejects_bad_configuration() -> None:
    with pytest.raises(ValueError, match="http"):
        DashboardReporter(make_machine(), "ftp://example.invalid")
    with pytest.raises(ValueError, match="queue_size"):
        DashboardReporter(make_machine(), queue_size=0)
