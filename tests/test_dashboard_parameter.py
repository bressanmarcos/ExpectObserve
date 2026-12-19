"""dashboard= on run() and resume(), sync and async."""

import asyncio
import builtins
import json
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any, cast

import pytest

from expect_observe import (
    Anomaly,
    AsyncMachine,
    AsyncState,
    Done,
    Expect,
    Finished,
    Machine,
    ObserverError,
    Paused,
    State,
)
from expect_observe.errors import DASHBOARD_INSTALL_COMMAND
from expect_observe.watch import _AsyncSession, _SyncSession
from expect_observe_dashboard import DashboardServer
from expect_observe_dashboard.server import (
    DASHBOARD_ANNOUNCEMENT,
    DEFAULT_DASHBOARD_HOST,
    DEFAULT_DASHBOARD_PORT,
    DEFAULT_DASHBOARD_URL,
)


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
    transitions = {"awaiting": ""}

    def detect(self, world):
        return world["screen"] == "start"

    def act(self, world, ctx):
        world["screen"] = "awaiting"
        return Expect("awaiting")


class Awaiting(State):
    name = "awaiting"
    handoff = True
    need = "code"
    transitions = {"end": "code accepted"}

    def detect(self, world):
        return world["screen"] == "awaiting"

    def act(self, world, ctx):
        if not ctx.get("code"):
            return Done()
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


def make_machine() -> Machine:
    return Machine("demo", states=[Form(), Sent()])


def get_json(url: str) -> Any:
    with urllib.request.urlopen(url, timeout=5) as response:
        return json.loads(response.read())


def announcements(stdout: str) -> list[str]:
    prefix = DASHBOARD_ANNOUNCEMENT.format(url="")
    return [
        line[len(prefix) :] for line in stdout.splitlines() if line.startswith(prefix)
    ]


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
    make_machine().run({"stage": "form"}, {}, poll=0)
    make_machine().run({"stage": "form"}, {}, poll=0, dashboard=False)
    assert imported == []


def test_reporting_posts_snapshot_and_keeps_the_server() -> None:
    with DashboardServer(port=0) as server:
        first = make_machine()
        second = make_machine()
        assert isinstance(
            first.run({"stage": "form"}, {}, poll=0, dashboard=server.url),
            Finished,
        )
        assert isinstance(
            second.run({"stage": "form"}, {}, poll=0, dashboard=server.url),
            Finished,
        )
        assert first.run_id and second.run_id and first.run_id != second.run_id
        detail = get_json(f"{server.url}/api/runs/{first.run_id}")
        assert detail["closed"] is True
        assert detail["snapshot"]["machine"] == "demo"
        assert [cycle["cycle"]["observed"] for cycle in detail["cycles"]] == [
            "form",
            "sent",
        ]
        runs = get_json(f"{server.url}/api/runs")["runs"]
        assert {run["run_id"] for run in runs} == {first.run_id, second.run_id}
        # The run closed its queue. The shared server is still up.
        assert get_json(f"{server.url}/healthz") == {"ok": True}


def test_url_target_does_not_print(capsys) -> None:
    with DashboardServer(port=0) as server:
        make_machine().run({"stage": "form"}, {}, poll=0, dashboard=server.url)
    assert announcements(capsys.readouterr().out) == []


def test_resume_reuses_run_id() -> None:
    with DashboardServer(port=0) as server:
        machine = Machine("handoff", states=[Start(), Awaiting(), End()])
        world = {"screen": "start"}
        ctx = {"code": None}
        assert machine.run(world, ctx, poll=0, dashboard=server.url) == Paused(
            "awaiting", "code"
        )
        run_id = machine.run_id
        assert run_id
        ctx["code"] = "000000"
        assert machine.resume(world, ctx, poll=0, dashboard=server.url) == Finished(
            "end"
        )
        assert machine.run_id == run_id
        runs = get_json(f"{server.url}/api/runs")["runs"]
        assert [run["run_id"] for run in runs] == [run_id]
        detail = get_json(f"{server.url}/api/runs/{run_id}")
        observed = [cycle["cycle"]["observed"] for cycle in detail["cycles"]]
        assert observed[0] == "start"
        assert "end" in observed
        assert detail["closed"] is True
        assert get_json(f"{server.url}/healthz") == {"ok": True}


def test_user_callback_and_dashboard_both_run_first_exception_wins() -> None:
    seen: list[tuple[str, object]] = []

    def on_observe(observation) -> None:
        seen.append(("observe", observation.observed))
        raise RuntimeError("user broke")

    def on_cycle(cycle) -> None:
        seen.append(("cycle", cycle.observed))

    with DashboardServer(port=0) as server:
        machine = make_machine()
        machine.on_observe(on_observe, wait=True, suppress=False)
        machine.on_cycle(on_cycle)
        with pytest.raises(ObserverError):
            machine.run(
                {"stage": "form"},
                {},
                poll=0,
                dashboard=server.url,
            )
        assert ("observe", "form") in seen
        assert ("cycle", "form") in seen
        runs = get_json(f"{server.url}/api/runs")["runs"]
        assert len(runs) == 1
        assert runs[0]["closed"] is True
        detail = get_json(f"{server.url}/api/runs/{runs[0]['run_id']}")
        assert detail["cycles"]


def test_dashboard_session_close_exception_is_swallowed() -> None:
    class MachineIdentity:
        seq = 0

        def _note_dashboard_seq(self, seq: int) -> None:
            self.seq = seq

    class Reporter:
        seq = 7

        def on_observe(self, _event) -> None:
            pass

        def on_cycle(self, _event) -> None:
            pass

        def close(self, _timeout: float) -> bool:
            raise RuntimeError("close failed")

        async def async_close(self, _timeout: float) -> bool:
            raise RuntimeError("close failed")

    identity = MachineIdentity()
    reporter = Reporter()
    sync_session = _SyncSession(cast("Any", identity), reporter, 1)
    sync_session.close()
    assert identity.seq == 7


def test_async_dashboard_session_close_exception_is_swallowed() -> None:
    class MachineIdentity:
        seq = 0

        def _note_dashboard_seq(self, seq: int) -> None:
            self.seq = seq

    class Reporter:
        seq = 9

        def on_observe(self, _event) -> None:
            pass

        def on_cycle(self, _event) -> None:
            pass

        async def close(self, _timeout: float) -> bool:
            raise RuntimeError("close failed")

    identity = MachineIdentity()
    reporter = Reporter()
    session = _AsyncSession(cast("Any", identity), reporter, 1)
    asyncio.run(session.close())
    assert identity.seq == 9


def test_close_on_anomaly_leaves_the_server_up() -> None:
    with DashboardServer(port=0) as server:
        machine = Machine("demo", states=[Blind()], unknown_grace_cycles=0)
        with pytest.raises(Anomaly) as excinfo:
            machine.run({}, {}, poll=0, dashboard=server.url)
        assert excinfo.value.kind == "unknown"
        assert machine.run_id
        detail = get_json(f"{server.url}/api/runs/{machine.run_id}")
        assert detail["closed"] is True
        assert detail["cycles"]
        assert detail["cycles"][-1]["cycle"]["observed"] is None
        assert get_json(f"{server.url}/healthz") == {"ok": True}


def test_negative_port_does_not_start_the_run() -> None:
    world = {"stage": "form"}
    machine = make_machine()
    with pytest.raises(ValueError, match="0"):
        machine.run(world, {}, poll=0, dashboard=-1)
    assert world["stage"] == "form"
    assert machine.run_id is None
    assert isinstance(machine.run(world, {}, poll=0), Finished)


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


def test_default_port_occupied_fails_and_does_not_start(tmp_path: Path) -> None:
    result = _run_script(tmp_path, "port_occupied.py", PORT_OCCUPIED)
    assert result.returncode == 0, result.stderr


def test_explicit_port_zero_picks_a_free_port(tmp_path: Path) -> None:
    result = _run_script(tmp_path, "port_zero.py", PORT_ZERO)
    assert result.returncode == 0, result.stderr
    urls = announcements(result.stdout)
    assert len(urls) == 1
    port = int(urls[0].rsplit(":", 1)[-1])
    assert port != DEFAULT_DASHBOARD_PORT
    assert urls[0].startswith(f"http://{DEFAULT_DASHBOARD_HOST}:")


def test_dashboard_true_prints_the_default_url_once(tmp_path: Path) -> None:
    result = _run_script(tmp_path, "dashboard_true.py", DASHBOARD_TRUE)
    assert result.returncode == 0, result.stderr
    assert announcements(result.stdout) == [DEFAULT_DASHBOARD_URL]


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
        transitions = {"awaiting": ""}

        async def detect(self, world):
            return world["screen"] == "start"

        async def act(self, world, ctx):
            world["screen"] = "awaiting"
            return Expect("awaiting")

    class AsyncAwaiting(AsyncState):
        name = "awaiting"
        handoff = True
        need = "code"
        transitions = {"end": ""}

        async def detect(self, world):
            return world["screen"] == "awaiting"

        async def act(self, world, ctx):
            if not ctx.get("code"):
                return Done()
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
        machine = AsyncMachine("demo", states=[Loading(), Ready()])
        result = await machine.run(
            {"stage": "loading"}, {}, poll=0, dashboard=server.url
        )
        assert isinstance(result, Finished)
        detail = get_json(f"{server.url}/api/runs/{machine.run_id}")
        assert [cycle["cycle"]["observed"] for cycle in detail["cycles"]] == [
            "loading",
            "ready",
        ]
        assert detail["closed"] is True

        handoff = AsyncMachine(
            "handoff", states=[AsyncStart(), AsyncAwaiting(), AsyncEnd()]
        )
        world = {"screen": "start"}
        ctx = {"code": None}
        paused = await handoff.run(world, ctx, poll=0, dashboard=server.url)
        assert paused == Paused("awaiting", "code")
        ctx["code"] = "000000"
        finished = await handoff.resume(world, ctx, poll=0, dashboard=server.url)
        assert finished == Finished("end")
        assert handoff.run_id
        resumed = get_json(f"{server.url}/api/runs/{handoff.run_id}")
        assert "end" in [cycle["cycle"]["observed"] for cycle in resumed["cycles"]]
        assert len(get_json(f"{server.url}/api/runs")["runs"]) == 2

        seen: list[str] = []

        async def on_observe(observation) -> None:
            seen.append(observation.observed or "none")
            raise RuntimeError("user broke")

        async def on_cycle(cycle) -> None:
            seen.append(f"cycle:{cycle.observed}")

        watched = AsyncMachine("demo", states=[Loading(), Ready()])
        watched.on_observe(on_observe, wait=True, suppress=False)
        watched.on_cycle(on_cycle)
        with pytest.raises(ObserverError):
            await watched.run(
                {"stage": "loading"},
                {},
                poll=0,
                dashboard=server.url,
            )
        assert seen[0] == "loading"
        assert any(item.startswith("cycle:") for item in seen)

        blind = AsyncMachine("blind", states=[AsyncBlind()], unknown_grace_cycles=0)
        with pytest.raises(Anomaly):
            await blind.run({}, {}, poll=0, dashboard=server.url)
        closed = get_json(f"{server.url}/api/runs/{blind.run_id}")
        assert closed["closed"] is True
        assert closed["cycles"]
        assert get_json(f"{server.url}/healthz") == {"ok": True}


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
machine = Machine("demo", states=[Form(), Sent()])
try:
    machine.run(world, {{}}, poll=0, dashboard=True)
except DashboardNotInstalled as exc:
    assert DASHBOARD_INSTALL_COMMAND in str(exc), exc
    assert {DASHBOARD_INSTALL_COMMAND!r} in str(exc)
else:
    raise SystemExit("expected DashboardNotInstalled")
assert world["stage"] == "form"
machine.run(world, {{}}, poll=0)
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
    async_machine = AsyncMachine("demo", states=[Loading(), Ready()])
    try:
        await async_machine.run(async_world, {{}}, poll=0, dashboard=True)
    except DashboardNotInstalled as exc:
        assert DASHBOARD_INSTALL_COMMAND in str(exc)
    else:
        raise SystemExit("expected async DashboardNotInstalled")
    assert async_world["stage"] == "loading"
    await async_machine.run(async_world, {{}}, poll=0)
    assert async_world["stage"] == "ready"


asyncio.run(check_async())
"""


PORT_OCCUPIED = """
import socket

from expect_observe import DashboardPortInUse, Expect, Finished, Machine, State
from expect_observe_dashboard.server import (
    DEFAULT_DASHBOARD_HOST,
    DEFAULT_DASHBOARD_PORT,
)


class Form(State):
    name = "form"
    transitions = {"sent": ""}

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


sock = socket.socket()
sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
sock.bind((DEFAULT_DASHBOARD_HOST, DEFAULT_DASHBOARD_PORT))
sock.listen()
try:
    world = {"stage": "form"}
    machine = Machine("demo", states=[Form(), Sent()])
    try:
        machine.run(world, {}, poll=0, dashboard=True)
    except DashboardPortInUse as exc:
        assert str(DEFAULT_DASHBOARD_PORT) in str(exc), exc
    else:
        raise SystemExit("expected DashboardPortInUse")
    assert world["stage"] == "form"
    assert machine.run_id is None
    result = machine.run(world, {}, poll=0)
    assert isinstance(result, Finished)
    assert world["stage"] == "sent"
finally:
    sock.close()
"""


PORT_ZERO = """
import json
import socket
import urllib.parse
import urllib.request

from expect_observe import Expect, Machine, State
from expect_observe import watch as wiring
from expect_observe_dashboard.server import (
    DEFAULT_DASHBOARD_HOST,
    DEFAULT_DASHBOARD_PORT,
)


class Form(State):
    name = "form"
    transitions = {"sent": ""}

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


def run(dashboard):
    machine = Machine("demo", states=[Form(), Sent()])
    machine.run({"stage": "form"}, {}, poll=0, dashboard=dashboard)
    return machine


sock = socket.socket()
sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
sock.bind((DEFAULT_DASHBOARD_HOST, DEFAULT_DASHBOARD_PORT))
sock.listen()
try:
    run(0)
    run(0)
    run(f"http://{DEFAULT_DASHBOARD_HOST}:0")
    server = wiring._SERVERS[(DEFAULT_DASHBOARD_HOST, 0)]
    port = urllib.parse.urlparse(server.url).port
    assert port != DEFAULT_DASHBOARD_PORT
    with urllib.request.urlopen(server.url + "/api/runs", timeout=5) as response:
        runs = json.loads(response.read())["runs"]
    assert len(runs) == 3
    assert all(item["closed"] for item in runs)
    assert all(item["last_observed"] == "sent" for item in runs)
    with urllib.request.urlopen(server.url + "/healthz", timeout=5) as response:
        assert json.loads(response.read())["ok"] is True
finally:
    sock.close()
"""


DASHBOARD_TRUE = """
import json
import urllib.request

from expect_observe import Expect, Machine, State
from expect_observe import watch as wiring
from expect_observe_dashboard.server import (
    DEFAULT_DASHBOARD_HOST,
    DEFAULT_DASHBOARD_PORT,
    DEFAULT_DASHBOARD_URL,
)


class Form(State):
    name = "form"
    transitions = {"sent": ""}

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


def run():
    Machine("demo", states=[Form(), Sent()]).run(
        {"stage": "form"}, {}, poll=0, dashboard=True
    )


run()
run()
server = wiring._SERVERS[(DEFAULT_DASHBOARD_HOST, DEFAULT_DASHBOARD_PORT)]
assert server.url == DEFAULT_DASHBOARD_URL
with urllib.request.urlopen(server.url + "/api/runs", timeout=5) as response:
    runs = json.loads(response.read())["runs"]
assert len(runs) == 2
assert all(item["closed"] for item in runs)
with urllib.request.urlopen(server.url + "/healthz", timeout=5) as response:
    assert json.loads(response.read())["ok"] is True
"""
