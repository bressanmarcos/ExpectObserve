"""The dashboard= machine setting, sync and async."""

import asyncio
import builtins
import json
import socket
import subprocess
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from expect_observe import (
    Anomaly,
    AsyncMachine,
    AsyncState,
    CallbackFailed,
    DashboardUnreachable,
    Expect,
    Finished,
    Machine,
    Paused,
    State,
)
from expect_observe.errors import DASHBOARD_INSTALL_COMMAND
from expect_observe_dashboard import DashboardServer
from expect_observe_dashboard.server import (
    DEFAULT_DASHBOARD_HOST,
)
from expect_observe_dashboard.watch import resolve_url


class Form(State):
    name = "form"
    transitions = {"sent": "submit"}

    def detect(self, world):
        return world["stage"] == "form"

    def act(self, world, ctx):
        world["stage"] = "sent"
        return Expect("sent")


class Sent(State):
    name = "sent"
    final = True

    def detect(self, world):
        return world["stage"] == "sent"


class Start(State):
    name = "start"
    transitions = {"awaiting": "", "entering": ""}

    def detect(self, world):
        return world["screen"] == "start"

    def act(self, world, ctx):
        world["screen"] = "awaiting"
        return Expect("awaiting", "entering")


class Awaiting(State):
    name = "awaiting"
    handoff = True
    transitions = {"entering": "code supplied"}

    def detect(self, world, ctx):
        return world["screen"] == "awaiting" and not ctx.get("code")


class Entering(State):
    name = "entering"
    transitions = {"end": "code accepted"}

    def detect(self, world, ctx):
        return world["screen"] == "awaiting" and bool(ctx.get("code"))

    def act(self, world, ctx):
        world["screen"] = "end"
        return Expect("end")


class End(State):
    name = "end"
    final = True

    def detect(self, world):
        return world["screen"] == "end"


class Blind(State):
    name = "blind"
    final = True

    def detect(self, world):
        return False


def make_machine(dashboard: bool | str = False) -> Machine:
    return Machine("demo", states=[Form(), Sent()], poll=0, dashboard=dashboard)


def get_json(url: str) -> Any:
    with urllib.request.urlopen(url, timeout=5) as response:
        return json.loads(response.read())


HEALTHY = {"ok": True, "service": "expect-observe-dashboard"}


def unused_port() -> int:
    with socket.socket() as sock:
        sock.bind((DEFAULT_DASHBOARD_HOST, 0))
        return sock.getsockname()[1]


def nowhere() -> str:
    return f"http://{DEFAULT_DASHBOARD_HOST}:{unused_port()}"


def test_dashboard_off_does_not_import_the_package(monkeypatch) -> None:
    imported: list[str] = []
    real_import = builtins.__import__

    def track(name, *args, **kwargs):
        if name == "expect_observe_dashboard" or name.startswith(
            "expect_observe_dashboard."
        ):
            imported.append(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", track)
    make_machine().run({"stage": "form"}, {})
    assert imported == []


def test_reporting_posts_snapshot_and_keeps_the_server() -> None:
    with DashboardServer(port=0) as server:
        first = make_machine(server.url)
        second = make_machine(server.url)
        assert isinstance(first.run({"stage": "form"}, {}), Finished)
        assert isinstance(second.run({"stage": "form"}, {}), Finished)
        assert first.run_id and second.run_id and first.run_id != second.run_id
        detail = get_json(f"{server.url}/api/runs/{first.run_id}")
        assert detail["closed"] is True
        assert detail["snapshot"]["machine"] == "demo"
        assert [item["record"]["observed"] for item in detail["records"]] == [
            "form",
            "sent",
        ]
        runs = get_json(f"{server.url}/api/runs")["runs"]
        assert {run["run_id"] for run in runs} == {first.run_id, second.run_id}
        # The run closed its queue. The shared server is still up.
        assert get_json(f"{server.url}/healthz") == HEALTHY


def test_a_url_names_a_running_dashboard() -> None:
    with DashboardServer(port=0) as running:
        assert resolve_url(running.url + "/") == running.url


def test_true_asks_the_default_url(monkeypatch) -> None:
    url = nowhere()
    monkeypatch.setattr("expect_observe_dashboard.watch.DEFAULT_DASHBOARD_URL", url)
    with pytest.raises(DashboardUnreachable, match=url):
        make_machine(True).run({"stage": "form"}, {})


def test_missing_dashboard_refuses_the_run_and_starts_none(monkeypatch, capsys) -> None:
    def refuse(*_args, **_kwargs):
        raise AssertionError("run() must not start a dashboard")

    monkeypatch.setattr(
        "expect_observe_dashboard.server.DashboardServer.__init__", refuse
    )
    port = unused_port()
    world = {"stage": "form"}
    machine = make_machine(f"http://{DEFAULT_DASHBOARD_HOST}:{port}")
    with pytest.raises(DashboardUnreachable, match="did not start"):
        machine.run(world, {})
    assert world["stage"] == "form"
    assert machine.run_id is None
    assert capsys.readouterr().out == ""
    with (
        pytest.raises(OSError),
        socket.create_connection((DEFAULT_DASHBOARD_HOST, port), timeout=1),
    ):
        pass
    monkeypatch.undo()
    with DashboardServer(port=port):
        assert isinstance(machine.run(world, {}), Finished)


class _NotADashboard(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        pass


def test_another_service_on_the_port_is_not_a_dashboard() -> None:
    other = ThreadingHTTPServer((DEFAULT_DASHBOARD_HOST, 0), _NotADashboard)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    try:
        url = f"http://{DEFAULT_DASHBOARD_HOST}:{other.server_address[1]}"
        with pytest.raises(DashboardUnreachable, match="not a dashboard"):
            make_machine(url).run({"stage": "form"}, {})
    finally:
        other.shutdown()
        other.server_close()


def test_missing_dashboard_on_resume_keeps_the_pause() -> None:
    port = unused_port()
    machine = Machine(
        "handoff",
        states=[Start(), Awaiting(), Entering(), End()],
        poll=0,
        dashboard=f"http://{DEFAULT_DASHBOARD_HOST}:{port}",
    )
    world = {"screen": "start"}
    ctx = {"code": None}
    with DashboardServer(port=port):
        assert machine.run(world, ctx) == Paused("awaiting")
    ctx["code"] = "000000"
    with pytest.raises(DashboardUnreachable):
        machine.run(world, ctx)
    assert world["screen"] == "awaiting"
    with DashboardServer(port=port):
        assert machine.run(world, ctx) == Finished("end")


def test_resume_reuses_run_id() -> None:
    with DashboardServer(port=0) as server:
        machine = Machine(
            "handoff",
            states=[Start(), Awaiting(), Entering(), End()],
            poll=0,
            dashboard=server.url,
        )
        world = {"screen": "start"}
        ctx = {"code": None}
        assert machine.run(world, ctx) == Paused("awaiting")
        run_id = machine.run_id
        assert run_id
        ctx["code"] = "000000"
        assert machine.run(world, ctx) == Finished("end")
        assert machine.run_id == run_id
        runs = get_json(f"{server.url}/api/runs")["runs"]
        assert [run["run_id"] for run in runs] == [run_id]
        detail = get_json(f"{server.url}/api/runs/{run_id}")
        observed = [item["record"]["observed"] for item in detail["records"]]
        assert observed[0] == "start"
        assert "end" in observed
        assert detail["closed"] is True
        assert get_json(f"{server.url}/healthz") == HEALTHY


def test_steps_report_as_one_execution() -> None:
    with DashboardServer(port=0) as server:
        machine = Machine(
            "handoff",
            states=[Start(), Awaiting(), Entering(), End()],
            poll=0,
            dashboard=server.url,
        )
        world = {"screen": "start"}
        ctx = {"code": "000000"}
        while machine.step(world, ctx) is None:
            pass
        runs = get_json(f"{server.url}/api/runs")["runs"]
        assert [run["run_id"] for run in runs] == [machine.run_id]
        detail = get_json(f"{server.url}/api/runs/{machine.run_id}")
        observed = [item["record"]["observed"] for item in detail["records"]]
        assert observed[0] == "start"
        assert "end" in observed


def test_strict_user_callback_stops_the_run_and_the_dashboard_still_reports() -> None:
    seen: list[tuple[str, object]] = []

    def on_observe(observation) -> None:
        seen.append(("observe", observation.observed))
        raise RuntimeError("user broke")

    def on_cycle(cycle) -> None:
        seen.append(("cycle", cycle.observed))

    with DashboardServer(port=0) as server:
        machine = make_machine(server.url)
        machine.on_observe(on_observe, suppress=False)
        machine.on_cycle(on_cycle)
        with pytest.raises(CallbackFailed) as failed:
            machine.run({"stage": "form"}, {})
        cause = failed.value.__cause__
        assert isinstance(cause, ExceptionGroup)
        assert [str(exc) for exc in cause.exceptions] == ["user broke"]
        assert ("observe", "form") in seen
        assert ("cycle", "form") in seen
        runs = get_json(f"{server.url}/api/runs")["runs"]
        assert len(runs) == 1
        assert runs[0]["closed"] is True
        detail = get_json(f"{server.url}/api/runs/{runs[0]['run_id']}")
        assert detail["records"]


def test_close_on_anomaly_leaves_the_server_up() -> None:
    with DashboardServer(port=0) as server:
        machine = Machine(
            "demo",
            states=[Blind()],
            unknown_grace_cycles=0,
            poll=0,
            dashboard=server.url,
        )
        with pytest.raises(Anomaly) as excinfo:
            machine.run({}, {})
        assert excinfo.value.kind == "unknown"
        assert machine.run_id
        detail = get_json(f"{server.url}/api/runs/{machine.run_id}")
        assert detail["closed"] is True
        assert detail["records"]
        assert detail["records"][-1]["record"]["observed"] is None
        assert get_json(f"{server.url}/healthz") == HEALTHY


@pytest.mark.parametrize("dashboard", [None, 8765, 0])
def test_a_dashboard_that_is_not_a_flag_or_url_is_refused(dashboard) -> None:
    with pytest.raises(TypeError, match="dashboard"):
        make_machine(dashboard)


@pytest.mark.parametrize(
    ("dashboard", "error"),
    [
        ("ftp://127.0.0.1:8765", ValueError),
        ("http://127.0.0.1:0", DashboardUnreachable),
    ],
)
def test_a_target_that_is_not_a_dashboard_url_does_not_start_the_run(
    dashboard, error
) -> None:
    world = {"stage": "form"}
    machine = make_machine(dashboard)
    for _ in range(2):
        with pytest.raises(error):
            machine.run(world, {})
    assert world["stage"] == "form"
    assert machine.run_id is None


def _run_script(
    tmp_path: Path, name: str, source: str
) -> subprocess.CompletedProcess[str]:
    script = tmp_path / name
    script.write_text(source, encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_missing_extra_is_named_and_the_run_does_not_start(tmp_path: Path) -> None:
    result = _run_script(
        tmp_path,
        "missing_extra.py",
        MISSING_EXTRA,
    )
    assert result.returncode == 0, result.stderr


def test_async_reporting_resume_callback_and_anomaly() -> None:
    asyncio.run(_async_cases())


async def _async_cases() -> None:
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

    class AsyncStart(AsyncState):
        name = "start"
        transitions = {"awaiting": "", "entering": ""}

        async def detect(self, world):
            return world["screen"] == "start"

        async def act(self, world, ctx):
            world["screen"] = "awaiting"
            return Expect("awaiting", "entering")

    class AsyncAwaiting(AsyncState):
        name = "awaiting"
        handoff = True
        transitions = {"entering": ""}

        async def detect(self, world, ctx):
            return world["screen"] == "awaiting" and not ctx.get("code")

    class AsyncEntering(AsyncState):
        name = "entering"
        transitions = {"end": ""}

        async def detect(self, world, ctx):
            return world["screen"] == "awaiting" and bool(ctx.get("code"))

        async def act(self, world, ctx):
            world["screen"] = "end"
            return Expect("end")

    class AsyncEnd(AsyncState):
        name = "end"
        final = True

        async def detect(self, world):
            return world["screen"] == "end"

    class AsyncBlind(AsyncState):
        name = "blind"
        final = True

        async def detect(self, world):
            return False

    with DashboardServer(port=0) as server:
        machine = AsyncMachine(
            "demo", states=[Loading(), Ready()], poll=0, dashboard=server.url
        )
        result = await machine.run({"stage": "loading"}, {})
        assert isinstance(result, Finished)
        detail = get_json(f"{server.url}/api/runs/{machine.run_id}")
        assert [item["record"]["observed"] for item in detail["records"]] == [
            "loading",
            "ready",
        ]
        assert detail["closed"] is True

        handoff = AsyncMachine(
            "handoff",
            states=[AsyncStart(), AsyncAwaiting(), AsyncEntering(), AsyncEnd()],
            poll=0,
            dashboard=server.url,
        )
        world = {"screen": "start"}
        ctx = {"code": None}
        paused = await handoff.run(world, ctx)
        assert paused == Paused("awaiting")
        ctx["code"] = "000000"
        finished = await handoff.run(world, ctx)
        assert finished == Finished("end")
        assert handoff.run_id
        resumed = get_json(f"{server.url}/api/runs/{handoff.run_id}")
        assert "end" in [item["record"]["observed"] for item in resumed["records"]]
        assert len(get_json(f"{server.url}/api/runs")["runs"]) == 2

        seen: list[str] = []

        async def on_observe(observation) -> None:
            seen.append(observation.observed or "none")
            raise RuntimeError("user broke")

        async def on_cycle(cycle) -> None:
            seen.append(f"cycle:{cycle.observed}")

        watched = AsyncMachine(
            "demo", states=[Loading(), Ready()], poll=0, dashboard=server.url
        )
        watched.on_observe(on_observe, suppress=False)
        watched.on_cycle(on_cycle)
        with pytest.raises(CallbackFailed):
            await watched.run({"stage": "loading"}, {})
        assert seen[0] == "loading"
        assert any(item.startswith("cycle:") for item in seen)

        blind = AsyncMachine(
            "blind",
            states=[AsyncBlind()],
            unknown_grace_cycles=0,
            poll=0,
            dashboard=server.url,
        )
        with pytest.raises(Anomaly):
            await blind.run({}, {})
        closed = get_json(f"{server.url}/api/runs/{blind.run_id}")
        assert closed["closed"] is True
        assert closed["records"]
        assert get_json(f"{server.url}/healthz") == HEALTHY

    unwatched = AsyncMachine(
        "demo", states=[Loading(), Ready()], poll=0, dashboard=nowhere()
    )
    with pytest.raises(DashboardUnreachable):
        await unwatched.run({"stage": "loading"}, {})
    assert unwatched.run_id is None


MISSING_EXTRA = f"""
import builtins

real_import = builtins.__import__


def guarded(name, *args, **kwargs):
    if name == "expect_observe_dashboard" or name.startswith(
        "expect_observe_dashboard."
    ):
        raise ImportError("simulated missing extra")
    return real_import(name, *args, **kwargs)


builtins.__import__ = guarded

import asyncio

from expect_observe import (
    AsyncMachine,
    AsyncState,
    DashboardNotInstalled,
    Expect,
    Machine,
    State,
)
from expect_observe.errors import DASHBOARD_INSTALL_COMMAND


class Form(State):
    name = "form"
    transitions = {{"sent": ""}}

    def detect(self, world):
        return world["stage"] == "form"

    def act(self, world, ctx):
        world["stage"] = "sent"
        return Expect("sent")


class Sent(State):
    name = "sent"
    final = True

    def detect(self, world):
        return world["stage"] == "sent"


world = {{"stage": "form"}}
machine = Machine("demo", states=[Form(), Sent()], poll=0, dashboard=True)
try:
    machine.run(world, {{}})
except DashboardNotInstalled as exc:
    assert DASHBOARD_INSTALL_COMMAND in str(exc), exc
    assert {DASHBOARD_INSTALL_COMMAND!r} in str(exc)
else:
    raise SystemExit("expected DashboardNotInstalled")
assert world["stage"] == "form"
Machine("demo", states=[Form(), Sent()], poll=0).run(world, {{}})
assert world["stage"] == "sent"


class Loading(AsyncState):
    name = "loading"
    transitions = {{"ready": ""}}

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


async def check_async():
    async_world = {{"stage": "loading"}}
    async_machine = AsyncMachine(
        "demo", states=[Loading(), Ready()], poll=0, dashboard=True
    )
    try:
        await async_machine.run(async_world, {{}})
    except DashboardNotInstalled as exc:
        assert DASHBOARD_INSTALL_COMMAND in str(exc)
    else:
        raise SystemExit("expected async DashboardNotInstalled")
    assert async_world["stage"] == "loading"
    plain = AsyncMachine("demo", states=[Loading(), Ready()], poll=0)
    await plain.run(async_world, {{}})
    assert async_world["stage"] == "ready"


asyncio.run(check_async())
"""
