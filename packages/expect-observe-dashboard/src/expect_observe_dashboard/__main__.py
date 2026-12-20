"""Run the dashboard server: ``python -m expect_observe_dashboard``."""

import argparse

from expect_observe_dashboard.server import (
    DEFAULT_DASHBOARD_HOST,
    DEFAULT_DASHBOARD_PORT,
    serve,
)


def _main() -> None:
    """Parse host and port, then serve until interrupted."""
    parser = argparse.ArgumentParser(
        prog="expect_observe_dashboard",
        description="Watch ExpectObserve machines run, locally.",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_DASHBOARD_HOST,
        help=f"interface to listen on (default: {DEFAULT_DASHBOARD_HOST})",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_DASHBOARD_PORT,
        help=f"port to listen on (default: {DEFAULT_DASHBOARD_PORT})",
    )
    args = parser.parse_args()
    serve(args.host, args.port)


if __name__ == "__main__":
    _main()
