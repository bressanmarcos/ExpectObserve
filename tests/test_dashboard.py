"""Dashboard: reporter never takes the cycle, server lists runs."""

import asyncio
import json
import threading
import time
import urllib.error
import urllib.request
from typing import Any, cast

import pytest

from expect_observe import (
    Anomaly,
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


HEALTHY = {"ok": True, "service": "expect-observe-dashboard"}


def make_machine() -> Machine:
    return Machine("demo", states=[Form(), Sent()], near_miss_max_missing=2)


def make_cycle(observed: str = "form", outcome: str | None = "expect:sent") -> Cycle:
    return Cycle(
        machine="demo",
        cycle=1,
        observed=observed,
        matched=(observed,),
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
        reporter = DashboardReporter(machine.snapshot(), url=server.url)
        result = machine.run(
            {"stage": "form"},
            {},
            poll=0,
            on_observe=reporter,
            on_cycle=reporter,
        )
        assert isinstance(result, Finished)
        assert reporter.close(timeout=5)
        assert reporter.sent == 4
        assert reporter.dropped == 0

        runs = get_json(f"{server.url}/api/runs")["runs"]
        assert len(runs) == 1
        assert runs[0]["run_id"] == reporter.run_id
        assert runs[0]["machine"] == "demo"
        assert runs[0]["active"] is False
        assert runs[0]["closed"] is True
        assert runs[0]["last_observed"] == "sent"
        assert runs[0]["record_count"] == 2

        detail = get_json(f"{server.url}/api/runs/{reporter.run_id}")
        assert [c["seq"] for c in detail["records"]] == [1, 2]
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
        url="http://127.0.0.1:1",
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
    reporter = DashboardReporter(sender=slow_sender)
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
        sender=blocking_sender,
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
    seqs = [c["seq"] for payload in payloads for c in payload["records"]]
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
            reporter = AsyncDashboardReporter(machine.snapshot(), url=server.url)
            result = await machine.run(
                {"stage": "loading"},
                {},
                poll=0,
                on_observe=reporter,
                on_cycle=reporter,
            )
            assert isinstance(result, Finished)
            assert await reporter.close(timeout=5)
            detail = get_json(f"{server.url}/api/runs/{reporter.run_id}")
            assert [c["record"]["observed"] for c in detail["records"]] == [
                "loading",
                "ready",
            ]
            assert [c["record"]["phase"] for c in detail["records"]] == [
                "complete",
                "complete",
            ]
            assert detail["closed"] is True

    asyncio.run(main())


def test_reporter_sequence_continues_for_the_same_run() -> None:
    with DashboardServer(port=0) as server:
        first = DashboardReporter(url=server.url, run_id="same", seq=0)
        first.on_cycle(make_cycle())
        assert first.close(timeout=5)
        assert first.seq == 1
        second = DashboardReporter(url=server.url, run_id="same", seq=first.seq)
        second.on_cycle(make_cycle(observed="sent", outcome=None))
        assert second.close(timeout=5)
        detail = get_json(f"{server.url}/api/runs/same")
        assert [item["seq"] for item in detail["records"]] == [1, 2]
        assert [item["record"]["observed"] for item in detail["records"]] == [
            "form",
            "sent",
        ]


def test_later_batch_for_same_run_appends_and_reopens() -> None:
    store = DashboardStore()

    def payload(seq: int, observed: str, closed: bool) -> dict[str, Any]:
        return {
            "machine": "demo",
            "records": [
                {
                    "seq": seq,
                    "record": {"observed": observed, "outcome": None},
                }
            ],
            "closed": closed,
        }

    store.ingest("r1", payload(1, "form", True))
    closed = store.detail("r1")
    assert closed is not None
    assert closed["closed"] is True
    store.ingest("r1", payload(2, "sent", False))
    detail = store.detail("r1")
    assert detail is not None
    assert detail["closed"] is False
    assert [item["seq"] for item in detail["records"]] == [1, 2]
    store.ingest("r1", {"machine": "demo", "records": [], "closed": True})
    ended = store.detail("r1")
    assert ended is not None
    assert ended["closed"] is True
    assert ended["record_count"] == 2


def test_server_health_and_unknown_run() -> None:
    with DashboardServer(port=0) as server:
        assert get_json(f"{server.url}/healthz") == HEALTHY
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            get_json(f"{server.url}/api/runs/nope")
        assert excinfo.value.code == 404


def test_store_marks_active_then_ended_by_silence() -> None:
    store = DashboardStore(active_window=0.05)
    payload = {
        "machine": "demo",
        "snapshot": {"states": [], "transitions": []},
        "records": [
            {
                "run_id": "r1",
                "seq": 1,
                "ts": time.time(),
                "record": {"observed": "form", "outcome": "none"},
            }
        ],
        "dropped": 0,
        "closed": False,
    }
    assert store.ingest("r1", payload) == 1
    assert store.list_runs()[0]["active"] is True
    time.sleep(0.07)
    assert store.list_runs()[0]["active"] is False

    open_store = DashboardStore(active_window=0.05)
    open_store.ingest(
        "r2",
        {
            "machine": "demo",
            "records": [
                {
                    "seq": 1,
                    "record": {
                        "observed": "form",
                        "outcome": None,
                        "phase": "observed",
                    },
                }
            ],
            "closed": False,
        },
    )
    time.sleep(0.07)
    assert open_store.list_runs()[0]["active"] is True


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
            "record": {"observed": observed, "outcome": outcome},
        }

    store = DashboardStore()
    store.ingest(
        "r1",
        {
            "machine": "demo",
            "snapshot": snapshot,
            "records": [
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
    store = DashboardStore(max_records_per_run=2)

    def envelope(seq: int, observed: str | None) -> dict[str, Any]:
        return {
            "run_id": "r1",
            "seq": seq,
            "ts": time.time(),
            "record": {"observed": observed, "outcome": "none"},
        }

    store.ingest(
        "r1",
        {
            "machine": "demo",
            "snapshot": None,
            "records": [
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
    assert [c["seq"] for c in detail["records"]] == [4, 6]
    assert detail["last_transition"] == {
        "source": "a",
        "target": "b",
        "seq": 2,
    }


def test_store_bounds_runs_and_cycles() -> None:
    store = DashboardStore(max_runs=2, max_records_per_run=2)
    for index in range(3):
        store.ingest(
            f"r{index}",
            {
                "machine": "demo",
                "snapshot": None,
                "records": [
                    {
                        "run_id": f"r{index}",
                        "seq": seq,
                        "ts": time.time(),
                        "record": {"observed": "a", "outcome": None},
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
    assert runs[0]["record_count"] == 2


def test_url_only_reporter_draws_observed_graph() -> None:
    with DashboardServer(port=0) as server:
        machine = make_machine()
        reporter = DashboardReporter(url=server.url)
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
        assert detail["dynamic_edges"] == []


def test_store_without_snapshot_derives_dynamic_from_observed() -> None:
    store = DashboardStore()
    store.ingest(
        "r1",
        {
            "machine": "demo",
            "snapshot": None,
            "records": [
                {
                    "run_id": "r1",
                    "seq": seq,
                    "ts": time.time(),
                    "record": {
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


def test_on_observe_updates_dashboard_before_act() -> None:
    release = threading.Event()
    entered = threading.Event()

    class SlowForm(State):
        name = "form"
        transitions = {"sent": "submit"}

        def detect(self, world):
            return {"form shown": world["stage"] == "form"}

        def act(self, world, ctx):
            entered.set()
            assert release.wait(timeout=5)
            world["stage"] = "sent"
            return Expect("sent")

    with DashboardServer(port=0) as server:
        machine = Machine("demo", states=[SlowForm(), Sent()])
        reporter = DashboardReporter(machine.snapshot(), url=server.url)
        result: dict[str, Any] = {}

        def run() -> None:
            result["value"] = machine.run(
                {"stage": "form"},
                {},
                poll=0,
                on_observe=reporter,
                on_cycle=reporter,
            )

        worker = threading.Thread(target=run)
        worker.start()
        assert entered.wait(timeout=5)
        deadline = time.monotonic() + 5
        detail = None
        while time.monotonic() < deadline:
            try:
                detail = get_json(f"{server.url}/api/runs/{reporter.run_id}")
            except urllib.error.URLError:
                time.sleep(0.01)
                continue
            if detail["records"]:
                break
            time.sleep(0.01)
        assert detail is not None
        open_turn = detail["records"][-1]["record"]
        assert open_turn["phase"] == "observed"
        assert open_turn["observed"] == "form"
        assert open_turn["outcome"] is None
        assert open_turn["evidence"]["form"]["form shown"] is True
        release.set()
        worker.join(timeout=5)
        assert isinstance(result["value"], Finished)
        assert reporter.close(timeout=5)
        detail = get_json(f"{server.url}/api/runs/{reporter.run_id}")
        assert [c["seq"] for c in detail["records"]] == [1, 2]
        assert [c["record"]["phase"] for c in detail["records"]] == [
            "complete",
            "complete",
        ]
        assert detail["records"][0]["record"]["outcome"] == "expect:sent"
        assert detail["last_transition"] == {
            "source": "form",
            "target": "sent",
            "seq": 2,
        }


def test_unknown_gap_keeps_the_move_from_the_last_confirmed_state() -> None:
    class Ready(State):
        name = "ready"

        def detect(self, world):
            return world["stage"] == "ready"

        def act(self, world, ctx):
            world["stage"] = "blank"
            world["blanks"] = 0
            return Expect("ready")

    class DoneState(State):
        name = "done"
        final = True

        def detect(self, world):
            return world["stage"] == "done"

    def sleep_for(world):
        def sleep(seconds: float) -> None:
            if world["stage"] != "blank":
                return
            world["blanks"] += 1
            if world["blanks"] >= 2:
                world["stage"] = "done"

        return sleep

    with DashboardServer(port=0) as server:
        machine = Machine("gap", states=[Ready(), DoneState()], unknown_grace_cycles=3)
        reporter = DashboardReporter(machine.snapshot(), url=server.url)
        world = {"stage": "ready", "blanks": 0}
        machine.run(
            world,
            {},
            poll=0,
            sleep=sleep_for(world),
            on_observe=reporter,
            on_cycle=reporter,
            on_unknown=lambda episode: None,
        )
        assert reporter.close(timeout=5)
        runs = get_json(f"{server.url}/api/runs")["runs"]
        assert runs[0]["last_label"] == "done"
        detail = get_json(f"{server.url}/api/runs/{reporter.run_id}")
        assert [item["record"]["observed"] for item in detail["records"]] == [
            "ready",
            None,
            "done",
        ]
        assert detail["last_transition"] == {
            "source": "ready",
            "target": "done",
            "seq": 3,
        }
        assert detail["dynamic_edges"] == [
            {"source": "ready", "target": "done", "count": 1}
        ]


def test_ambiguous_run_is_labeled_ambiguous() -> None:
    class Left(State):
        name = "left"

        def detect(self, world):
            return {"shared": world["both"]}

    class Right(State):
        name = "right"

        def detect(self, world):
            return {"shared": world["both"]}

    with DashboardServer(port=0) as server:
        machine = Machine("tie", states=[Left(), Right()], perpetual=True)
        reporter = DashboardReporter(machine.snapshot(), url=server.url)
        try:
            machine.run(
                {"both": True},
                {},
                poll=0,
                on_observe=reporter,
                on_cycle=reporter,
            )
        except Anomaly as anomaly:
            assert anomaly.kind == "ambiguous"
        assert reporter.close(timeout=5)
        runs = get_json(f"{server.url}/api/runs")["runs"]
        assert runs[0]["last_observed"] is None
        assert runs[0]["last_label"] == "ambiguous"


def test_finished_cycle_keeps_the_tie_of_its_observation() -> None:
    store = DashboardStore()

    def record(phase: str, **fields: Any) -> dict[str, Any]:
        return {
            "machine": "tie",
            "records": [
                {"seq": 1, "record": {"observed": None, "phase": phase, **fields}}
            ],
        }

    store.ingest("r1", record("observed", candidates=["left", "right"]))
    store.ingest("r1", record("complete", matched=["low", "left", "right"]))
    detail = store.detail("r1")
    assert detail is not None
    record = detail["records"][-1]["record"]
    assert record["phase"] == "complete"
    assert record["candidates"] == ["left", "right"]
    assert record["matched"] == ["low", "left", "right"]
    assert detail["last_label"] == "ambiguous"


def test_reporter_rejects_bad_configuration() -> None:
    with pytest.raises(ValueError, match="http"):
        DashboardReporter(url="ftp://example.invalid")
    with pytest.raises(ValueError, match="queue_size"):
        DashboardReporter(queue_size=0)
    with pytest.raises(TypeError, match="MachineSnapshot"):
        DashboardReporter(cast("Any", make_machine()))
    with pytest.raises(TypeError, match="MachineSnapshot"):
        DashboardReporter(cast("Any", "http://127.0.0.1:8765"))
