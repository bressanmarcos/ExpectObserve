"""Named failures a machine can raise instead of guessing."""

from collections.abc import Sequence

from expect_observe.types import NearMiss

# Quoted by DashboardNotInstalled. The core install does not include
# the dashboard; this is the command that adds it.
DASHBOARD_INSTALL_COMMAND = 'pip install "expect-observe[dashboard]"'


class Anomaly(Exception):
    """Observation or execution could not close deterministically.

    Attributes:
        kind: Machine-readable category, such as ``"unknown"``,
            ``"ambiguous"``, ``"timeout"``, ``"act_budget"``,
            ``"undeclared"``, or ``"max_cycles"``.
        detail: Human-readable context for the failure.
        near_misses: States that almost matched the observation,
            fewest missing checks first. Carried by the observation
            anomalies, ``"unknown"`` and ``"ambiguous"``, computed
            from the evidence under the machine's
            ``near_miss_max_missing``; empty for the other kinds
            and when nothing came close.
    """

    def __init__(
        self,
        kind: str,
        detail: str,
        near_misses: tuple[NearMiss, ...] = (),
    ) -> None:
        """Create an anomaly.

        Args:
            kind: Machine-readable category.
            detail: Human-readable context.
            near_misses: States that almost matched, if any.
        """
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail
        self.near_misses = near_misses


class CallbackFailed(ExceptionGroup[Exception]):
    """Callbacks registered with ``suppress=False`` raised, so the run stopped.

    Every callback of the event ran first; the exceptions of the ones
    that do not suppress are grouped here, in registration order.
    """

    def derive(self, excs: Sequence[Exception]) -> "CallbackFailed":
        """Keep the type when the group is split, as by ``except*``."""
        return CallbackFailed(self.message, excs)


class MachineAlreadyRan(RuntimeError):
    """A machine was asked to run a second time.

    A machine carries one execution: its state instances carry per-execution
    fields, and reusing them for another execution would smuggle stale state
    into it. Build a fresh machine for another execution, typically by
    calling the builder function that assembled this one again. The
    refusal also applies while the execution is paused at a handoff: that
    pause continues through :meth:`Machine.resume` or
    :meth:`AsyncMachine.resume`, never a second
    ``run()``. Observed transitions learned by earlier executions survive
    recreation through the ``store`` file, when one is configured.
    """


class NoActiveRun(RuntimeError):
    """``get_runtime()`` was called outside a machine run.

    The runtime snapshot describes one cycle of one execution, and exists
    only while a state's ``detect()`` or ``act()`` is running inside
    that execution. Outside it there is no current state, previous state,
    or cycle to report, so the call refuses instead of inventing
    one.
    """


class DashboardNotInstalled(RuntimeError):
    """The dashboard extra is not installed, so the run did not start.

    ``dashboard`` on ``run()`` or ``resume()`` needs the separate
    ``expect-observe-dashboard`` distribution. The core install does
    not include it. Install the extra, then run again.
    """

    def __init__(self, message: str | None = None) -> None:
        """Create the error, quoting the install command by default."""
        super().__init__(
            message
            or (
                "the dashboard extra is not installed, so the run did not "
                f"start. Install it with: {DASHBOARD_INSTALL_COMMAND}"
            )
        )


class DashboardUnreachable(RuntimeError):
    """No dashboard answered at the ``dashboard`` target, so the run did not start.

    ``run()`` and ``resume()`` never start a dashboard. They check
    that one is running before the machine moves, and refuse when
    nothing answers or the answer is not a dashboard. Start one with
    ``python -m expect_observe_dashboard``, or pass the URL of one
    that is running.
    """


class ResumeNotAllowed(RuntimeError):
    """A machine was asked to resume without a handoff pause.

    ``resume()`` continues an execution paused at a handoff state, and only
    that. Before any run, after a final state, after ``Done()`` in a
    state that is not a handoff, after an anomaly, and after a stop
    request, the execution is over or never started: build a fresh machine
    through the builder for another execution.
    """
