"""Observer topics shared by synchronous and asynchronous machines."""

from collections.abc import Awaitable, Callable
from typing import Generic, TypeVar

from expect_observe.errors import ObserverError

_T = TypeVar("_T")
_Observer = TypeVar("_Observer")


class _Topic(Generic[_Observer]):
    """Keep independent registrations and snapshot them for each emission."""

    def __init__(self) -> None:
        self._observers: list[tuple[_Observer, bool]] = []

    def add(self, observer: _Observer, *, suppress: bool = True) -> Callable[[], None]:
        """Register a callable and return an idempotent unsubscriber."""
        if not callable(observer):
            raise TypeError("observer must be callable")
        if not isinstance(suppress, bool):
            raise TypeError("suppress must be a bool")
        registration = (observer, suppress)
        self._observers.append(registration)

        def unsubscribe() -> None:
            for index, entry in enumerate(self._observers):
                if entry is registration:
                    del self._observers[index]
                    break

        return unsubscribe

    def __bool__(self) -> bool:
        return bool(self._observers)

    @staticmethod
    def _raise_errors(errors: list[Exception]) -> None:
        if errors:
            raise ObserverError("observer emission failed") from ExceptionGroup(
                "observer exceptions", errors
            )


class _SyncTopic(_Topic[Callable[[_T], None]], Generic[_T]):
    """Emit to synchronous observers in registration order."""

    def emit(self, event: _T) -> None:
        """Call every observer, collecting unsuppressed exceptions."""
        errors: list[Exception] = []
        for observer, suppress in tuple(self._observers):
            try:
                observer(event)
            except Exception as exc:
                if not suppress:
                    errors.append(exc)
        self._raise_errors(errors)


class _AsyncTopic(_Topic[Callable[[_T], Awaitable[None]]], Generic[_T]):
    """Emit sequentially to asynchronous observers."""

    async def emit(self, event: _T) -> None:
        """Await every observer, collecting unsuppressed exceptions."""
        errors: list[Exception] = []
        for observer, suppress in tuple(self._observers):
            try:
                await observer(event)
            except Exception as exc:
                if not suppress:
                    errors.append(exc)
        self._raise_errors(errors)
