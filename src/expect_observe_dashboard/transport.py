"""HTTP transport for reporter batches.

The reporter depends on a sender, not on ``urllib``. Tests pass
another sender with the same call shape. The default sender posts
JSON and raises on transport or HTTP failure; the reporter catches
that and counts the drop.
"""

import json
import urllib.parse
import urllib.request
from typing import Any, Protocol


class BatchSender(Protocol):
    """Post one JSON payload to one URL within one timeout."""

    def __call__(self, url: str, payload: dict[str, Any], timeout: float) -> None:
        """Send ``payload`` to ``url`` or raise."""


def checked_url(url: str) -> str:
    """Return ``url`` without a trailing slash, or raise.

    Raises:
        ValueError: If ``url`` is not an http or https URL.
    """
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("dashboard url must be an http or https URL")
    return url.rstrip("/")


def post_json(url: str, payload: dict[str, Any], timeout: float) -> None:
    """Post one JSON payload, raising on transport or HTTP failure."""
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        response.read()
