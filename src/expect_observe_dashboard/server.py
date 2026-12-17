"""Dashboard server: Python standard library only, memory only.

The server accepts reporter batches, keeps executions through a
store, and serves one page. It listens on localhost by default:
state and check names come from the watched application and say
more than an open network should hear.
"""

import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Any, Protocol

from expect_observe_dashboard.store import DashboardStore

_MAX_BODY = 5_000_000
"""Largest accepted batch body, in bytes."""

DEFAULT_DASHBOARD_HOST = "127.0.0.1"
"""Interface the local dashboard binds unless a URL names another."""

DEFAULT_DASHBOARD_PORT = 8765
"""Default dashboard port.

``dashboard=True`` uses this port and fails if it is taken. Only an
explicit ``0`` picks a free port instead.
"""

DEFAULT_DASHBOARD_URL = f"http://{DEFAULT_DASHBOARD_HOST}:{DEFAULT_DASHBOARD_PORT}"
"""URL of the default local dashboard."""

DASHBOARD_ANNOUNCEMENT = "ExpectObserve dashboard at {url}"
"""Printed once when a local dashboard starts. No browser is opened."""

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


class RunStore(Protocol):
    """Store the HTTP server reads and writes."""

    def ingest(self, run_id: str, payload: dict[str, Any]) -> int:
        """Accept one reporter batch."""

    def list_runs(self) -> list[dict[str, Any]]:
        """Summaries of kept executions."""

    def detail(self, run_id: str) -> dict[str, Any] | None:
        """One execution, or ``None`` when it is unknown."""


def _asset_bytes(name: str) -> bytes:
    """Read one page asset from the installed package."""
    return (files("expect_observe_dashboard") / "assets" / name).read_bytes()


class _HttpServer(ThreadingHTTPServer):
    """Threading HTTP server carrying the dashboard store."""

    store: RunStore


class _Handler(BaseHTTPRequestHandler):
    """HTTP surface: page, assets, run list, detail, batch intake."""

    server_version = "ExpectObserveDashboard/1"

    @property
    def _store(self) -> RunStore:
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
        self.send_header("Cache-Control", "no-store")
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
        host: str = DEFAULT_DASHBOARD_HOST,
        port: int = DEFAULT_DASHBOARD_PORT,
        *,
        store: RunStore | None = None,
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


def serve(
    host: str = DEFAULT_DASHBOARD_HOST,
    port: int = DEFAULT_DASHBOARD_PORT,
) -> None:
    """Run the dashboard in the calling thread until interrupted.

    Args:
        host: Interface to listen on. Localhost by default.
        port: Port to listen on.
    """
    server = DashboardServer(host, port)
    print(DASHBOARD_ANNOUNCEMENT.format(url=server.url), flush=True)
    server.serve_forever()
