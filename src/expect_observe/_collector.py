"""Private dispatch for the callbacks accepted by a machine stretch."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable


class _Collector:
    """Dispatch existing event callbacks without changing their delivery."""

    __slots__ = ("anomaly", "cycle", "handoff", "observe", "unknown")

    def __init__(
        self,
        anomaly: Callable[..., Any] | None,
        handoff: Callable[..., Any] | None,
        unknown: Callable[..., Any] | None,
        cycle: Callable[..., Any] | None,
        observe: Callable[..., Any] | None,
    ) -> None:
        """Store the callbacks registered for one run or resume stretch."""
        self.anomaly = anomaly
        self.handoff = handoff
        self.unknown = unknown
        self.cycle = cycle
        self.observe = observe

    @classmethod
    def create(
        cls,
        anomaly: Callable[..., Any] | None,
        handoff: Callable[..., Any] | None,
        unknown: Callable[..., Any] | None,
        cycle: Callable[..., Any] | None,
        observe: Callable[..., Any] | None,
    ) -> _Collector | None:
        """Return no collector when this stretch has no callbacks."""
        if (
            anomaly is None
            and handoff is None
            and unknown is None
            and cycle is None
            and observe is None
        ):
            return None
        return cls(anomaly, handoff, unknown, cycle, observe)

    def has(self, topic: str) -> bool:
        """Whether a callback is registered for ``topic``."""
        return getattr(self, topic) is not None

    def emit(self, topic: str, event: Any) -> Any:
        """Invoke a registered synchronous callback, if present."""
        callback = getattr(self, topic)
        if callback is not None:
            return callback(event)
        return None

    def emit_if_truthy(self, topic: str, event: Any) -> Any:
        """Preserve callback sites that historically tested truthiness."""
        callback = getattr(self, topic)
        if callback:
            return callback(event)
        return None

    async def emit_async(self, topic: str, event: Any) -> Any:
        """Await a registered asynchronous callback, if present."""
        callback = getattr(self, topic)
        if callback is not None:
            return await callback(event)
        return None
