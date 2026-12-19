"""Observer topics and ordered fire-and-forget delivery."""

import contextvars
import queue
import threading
from collections.abc import Awaitable, Callable
from typing import Generic, TypeVar

from expect_observe.errors import InvalidObserverOptions, ObserverError

_T = TypeVar("_T")
_Observer = TypeVar("_Observer")
_Delivery = TypeVar("_Delivery")


class _Topic(Generic[_Observer]):
    """Keep independent registrations and snapshot them for each emission."""

    def __init__(self, record_suppressed: Callable[[Exception], None]) -> None:
        self._observers: list[tuple[_Observer, bool, bool]] = []
        self._record_suppressed = record_suppressed
        self._lock = threading.Lock()

    def add(
        self,
        observer: _Observer,
        *,
        wait: bool = False,
        suppress: bool = True,
    ) -> Callable[[], None]:
        """Register a callable and return an idempotent unsubscriber."""
        if not callable(observer):
            raise TypeError("observer must be callable")
        if (
            not isinstance(wait, bool)
            or not isinstance(suppress, bool)
            or (not wait and not suppress)
        ):
            raise InvalidObserverOptions(
                "wait and suppress must be bools; wait=False requires suppress=True"
            )
        registration = (observer, wait, suppress)
        with self._lock:
            self._observers.append(registration)

        def unsubscribe() -> None:
            with self._lock:
                for index, entry in enumerate(self._observers):
                    if entry is registration:
                        del self._observers[index]
                        break

        return unsubscribe

    def __bool__(self) -> bool:
        with self._lock:
            return bool(self._observers)

    def _snapshot(self) -> tuple[tuple[_Observer, bool, bool], ...]:
        with self._lock:
            return tuple(self._observers)

    @staticmethod
    def _raise_errors(errors: list[Exception]) -> None:
        if errors:
            raise ObserverError("observer emission failed") from ExceptionGroup(
                "observer exceptions", errors
            )


class _SyncTopic(_Topic[Callable[[_T], None]], Generic[_T]):
    """Emit to synchronous observers in registration order."""

    def __init__(
        self,
        record_suppressed: Callable[[Exception], None],
        schedule: Callable[[Callable[[_T], None], _T], None],
    ) -> None:
        super().__init__(record_suppressed)
        self._schedule = schedule

    def emit(self, event: _T) -> None:
        """Call waited observers and schedule fire-and-forget observers."""
        errors: list[Exception] = []
        for observer, wait, suppress in self._snapshot():
            if not wait:
                self._schedule(observer, event)
                continue
            try:
                observer(event)
            except Exception as exc:
                if suppress:
                    self._record_suppressed(exc)
                else:
                    errors.append(exc)
        self._raise_errors(errors)


class _AsyncTopic(_Topic[Callable[[_T], Awaitable[None]]], Generic[_T]):
    """Emit sequentially to asynchronous observers."""

    def __init__(
        self,
        record_suppressed: Callable[[Exception], None],
        schedule: Callable[
            [Callable[[_T], Awaitable[None]], _T],
            None,
        ],
    ) -> None:
        super().__init__(record_suppressed)
        self._schedule = schedule

    async def emit(self, event: _T) -> None:
        """Await waited observers and schedule fire-and-forget observers."""
        errors: list[Exception] = []
        for observer, wait, suppress in self._snapshot():
            if not wait:
                self._schedule(observer, event)
                continue
            try:
                await observer(event)
            except Exception as exc:
                if suppress:
                    self._record_suppressed(exc)
                else:
                    errors.append(exc)
        self._raise_errors(errors)


class _SyncDeliveryQueue(Generic[_Delivery]):
    """One lazy daemon worker with FIFO delivery and captured contexts."""

    def __init__(self, record_suppressed: Callable[[Exception], None]) -> None:
        self._record_suppressed = record_suppressed
        self._queue: queue.Queue[
            tuple[contextvars.Context, Callable[[], None]] | None
        ] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._fatal_errors: list[BaseException] = []

    def submit(self, observer: Callable[[_Delivery], None], event: _Delivery) -> None:
        """Queue one delivery with the context of its emission."""
        context = contextvars.copy_context()

        def deliver() -> None:
            observer(event)

        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._work,
                    name="expect-observe-observers",
                    daemon=True,
                )
                self._thread.start()
            self._queue.put((context, deliver))

    def _work(self) -> None:
        while True:
            delivery = self._queue.get()
            try:
                if delivery is None:
                    return
                context, callback = delivery
                try:
                    context.run(callback)
                except Exception as exc:
                    self._record_suppressed(exc)
                except BaseException as exc:
                    self._fatal_errors.append(exc)
            finally:
                self._queue.task_done()

    def close(self) -> BaseException | None:
        """Drain all deliveries and stop the worker without leaving a thread."""
        with self._lock:
            thread = self._thread
            if thread is None:
                return None
            self._queue.join()
            self._queue.put(None)
            self._queue.join()
            thread.join()
            self._thread = None
            errors, self._fatal_errors = self._fatal_errors, []
            if errors:
                return BaseExceptionGroup("fire-and-forget observer failures", errors)
            return None


def _raise_cleanup_errors(
    active_error: BaseException | None,
    cleanup_errors: list[BaseException],
) -> None:
    """Keep an active run error primary while retaining cleanup errors."""
    if active_error is not None:
        if cleanup_errors:
            raise active_error from BaseExceptionGroup(
                "observer and dashboard cleanup failures", cleanup_errors
            )
        return
    if len(cleanup_errors) == 1:
        raise cleanup_errors[0]
    if cleanup_errors:
        raise BaseExceptionGroup(
            "observer and dashboard cleanup failures", cleanup_errors
        )
