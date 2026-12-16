"""Run the dashboard server: ``python -m expect_observe_dashboard``."""

import argparse

from expect_observe_dashboard.server import serve


def main() -> None:
    """Parse host and port, then serve until interrupted."""
    parser = argparse.ArgumentParser(
        prog="expect_observe_dashboard",
        description="Watch ExpectObserve machines run, locally.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="interface to listen on (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="port to listen on (default: 8765)",
    )
    args = parser.parse_args()
    serve(args.host, args.port)


if __name__ == "__main__":
    main()
