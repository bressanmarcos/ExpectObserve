"""The callbacks a machine notifies: one subscriber list per event.

``machine.on_observe(callback)`` and its siblings add a subscriber and
return the function that removes it. The loop emits each event to
every subscriber of the moment, in registration order. A subscriber
that suppresses has its exception logged and ignored; the exceptions
of the others are collected while the rest still run, then raised
together as :class:`CallbackFailed`, which ends the run.
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from expect_observe.errors import CallbackFailed

_logger = logging.getLogger("expect_observe")


@dataclass(eq=False)
class _Subscription:
    """One registration; identity, not the callback, is what unsubscribes."""

    callback: Callable[[Any], Any]
    suppress: bool


class Subscribers:
    """The subscribers of one event, in registration order."""

    def __init__(self, event: str) -> None:
        """Start with no subscriber for ``event``, named in errors and logs."""
        self._event = event
        self._subscriptions: list[_Subscription] = []

    def __bool__(self) -> bool:
        """Whether anyone listens, so the loop builds nothing for no one."""
        return bool(self._subscriptions)

    def add(self, callback: Callable[[Any], Any], suppress: bool) -> Callable[[], None]:
        """Subscribe ``callback`` and return the function that unsubscribes it.

        Unsubscribing twice, or after the machine dropped the
        subscriber, does nothing.
        """
        if not callable(callback):
            raise TypeError(f"on_{self._event} needs a callable")
        subscription = _Subscription(callback, suppress)
        self._subscriptions.append(subscription)

        def unsubscribe() -> None:
            if subscription in self._subscriptions:
                self._subscriptions.remove(subscription)

        return unsubscribe

    def emit(self, event: Any) -> list[Any]:
        """Call every subscriber, then raise what the strict ones raised.

        Returns:
            The values the subscribers returned, suppressed failures
            left out.

        Raises:
            CallbackFailed: If a subscriber with ``suppress=False``
                raised. Every subscriber ran first.
        """
        results: list[Any] = []
        errors: list[Exception] = []
        for subscription in tuple(self._subscriptions):
            try:
                results.append(subscription.callback(event))
            except Exception as exc:
                if subscription.suppress:
                    self._log(exc)
                else:
                    errors.append(exc)
        self._raise(errors)
        return results

    async def emit_async(self, event: Any) -> list[Any]:
        """Async twin of :meth:`emit`.

        Subscribers that suppress run concurrently, gathered. The
        strict ones run one after another, in registration order,
        alongside them.
        """
        subscriptions = tuple(self._subscriptions)
        strict = [s for s in subscriptions if not s.suppress]
        loose = [s for s in subscriptions if s.suppress]
        (results, errors), *loose_results = await asyncio.gather(
            self._in_order(strict, event),
            *(self._quietly(s, event) for s in loose),
        )
        self._raise(errors)
        return results + [r for r in loose_results if r is not _FAILED]

    async def _in_order(
        self, strict: list[_Subscription], event: Any
    ) -> tuple[list[Any], list[Exception]]:
        """Await the strict subscribers in order, collecting their exceptions."""
        results: list[Any] = []
        errors: list[Exception] = []
        for subscription in strict:
            try:
                results.append(await subscription.callback(event))
            except Exception as exc:
                errors.append(exc)
        return results, errors

    async def _quietly(self, subscription: _Subscription, event: Any) -> Any:
        """Await one suppressing subscriber, logging what it raises."""
        try:
            return await subscription.callback(event)
        except Exception as exc:
            self._log(exc)
            return _FAILED

    def _log(self, exc: Exception) -> None:
        """Record a suppressed failure where the run's warnings go."""
        _logger.warning("an on_%s callback raised", self._event, exc_info=exc)

    def _raise(self, errors: list[Exception]) -> None:
        """Stop the run with the strict subscribers' exceptions, if any."""
        if errors:
            raise CallbackFailed(f"on_{self._event} callback failed", errors)


_FAILED = object()
"""Result of a suppressed failure, left out of the returned values."""


@dataclass
class Events:
    """Every event a machine notifies."""

    observe: Subscribers = field(default_factory=lambda: Subscribers("observe"))
    cycle: Subscribers = field(default_factory=lambda: Subscribers("cycle"))
    unknown: Subscribers = field(default_factory=lambda: Subscribers("unknown"))
    anomaly: Subscribers = field(default_factory=lambda: Subscribers("anomaly"))
    handoff: Subscribers = field(default_factory=lambda: Subscribers("handoff"))
