"""Private callback bundles for one machine stretch."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from expect_observe.errors import Anomaly
from expect_observe.types import Cycle, Observation, Paused, UnknownState


@dataclass(frozen=True, slots=True, kw_only=True)
class _SyncCollector:
    observe: Callable[[Observation], None] | None = None
    cycle: Callable[[Cycle], None] | None = None
    unknown: Callable[[UnknownState], None] | None = None
    anomaly: Callable[[Anomaly], None] | None = None
    handoff: Callable[[Paused], bool] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class _AsyncCollector:
    observe: Callable[[Observation], Awaitable[None]] | None = None
    cycle: Callable[[Cycle], Awaitable[None]] | None = None
    unknown: Callable[[UnknownState], Awaitable[None]] | None = None
    anomaly: Callable[[Anomaly], None] | None = None
    handoff: Callable[[Paused], Awaitable[bool]] | None = None
