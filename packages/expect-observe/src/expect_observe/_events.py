"""The callbacks a machine notifies: one subscriber list per event.

``machine.on_observe(callback)`` and its siblings add a subscriber and
return the function that removes it. The loop emits each event to
every subscriber of the moment: one after another in registration
order on a sync machine, all at once with :func:`asyncio.gather` on
an async one. A subscriber that suppresses has its exception logged
and ignored; the exceptions of the others are collected while the
rest still run, then grouped, in registration order, in an
``ExceptionGroup`` that causes the :class:`CallbackFailed` ending the
run.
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
            The values the subscribers returned, in registration
            order, suppressed failures left out.

        Raises:
            CallbackFailed: If a subscriber with ``suppress=False``
                raised. Every subscriber ran first.
        """
        subscriptions = tuple(self._subscriptions)
        outcomes: list[Any] = []
        for subscription in subscriptions:
            try:
                outcomes.append(subscription.callback(event))
            except Exception as exc:
                outcomes.append(exc)
        return self._settle(subscriptions, outcomes)

    async def emit_async(self, event: Any) -> list[Any]:
        """Async twin of :meth:`emit`: every subscriber runs concurrently."""
        subscriptions = tuple(self._subscriptions)
        outcomes = await asyncio.gather(
            *(_awaited(s.callback, event) for s in subscriptions),
            return_exceptions=True,
        )
        return self._settle(subscriptions, outcomes)

    def _settle(
        self, subscriptions: tuple[_Subscription, ...], outcomes: list[Any]
    ) -> list[Any]:
        """Log suppressed failures, raise strict ones, return the values."""
        results: list[Any] = []
        errors: list[Exception] = []
        for subscription, outcome in zip(subscriptions, outcomes, strict=True):
            if not isinstance(outcome, BaseException):
                results.append(outcome)
            elif not isinstance(outcome, Exception):
                raise outcome
            elif subscription.suppress:
                _logger.warning(
                    "an on_%s callback raised", self._event, exc_info=outcome
                )
            else:
                errors.append(outcome)
        if errors:
            message = f"on_{self._event} callback failed"
            raise CallbackFailed(message) from ExceptionGroup(message, errors)
        return results


async def _awaited(callback: Callable[[Any], Any], event: Any) -> Any:
    """Await one subscriber, so a synchronous raise lands in ``gather``."""
    return await callback(event)


@dataclass
class Events:
    """Every event a machine notifies."""

    observe: Subscribers = field(default_factory=lambda: Subscribers("observe"))
    cycle: Subscribers = field(default_factory=lambda: Subscribers("cycle"))
    unknown: Subscribers = field(default_factory=lambda: Subscribers("unknown"))
    anomaly: Subscribers = field(default_factory=lambda: Subscribers("anomaly"))
    handoff: Subscribers = field(default_factory=lambda: Subscribers("handoff"))
