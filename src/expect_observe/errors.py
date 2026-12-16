"""Named failures a machine can raise instead of guessing."""

from expect_observe.types import NearMiss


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


class MachineAlreadyRan(RuntimeError):
    """A machine was asked to run a second time.

    A machine carries one job: its state instances carry per-job
    fields, and reusing them for another job would smuggle stale state
    into it. Build a fresh machine for another job, typically by
    calling the builder function that assembled this one again. The
    refusal also applies while the job is paused at a handoff: that
    pause continues through :meth:`Machine.resume` or
    :meth:`AsyncMachine.resume`, never a second
    ``run()``. Observed transitions learned by earlier jobs survive
    recreation through the ``store`` file, when one is configured.
    """


class NoActiveRun(RuntimeError):
    """``get_runtime()`` was called outside a machine run.

    The runtime snapshot describes one cycle of one job, and exists
    only while a state's ``detect()`` or ``act()`` is running inside
    that job. Outside it there is no current state, previous state,
    or cycle to report, so the call refuses instead of inventing
    one.
    """


class ResumeNotAllowed(RuntimeError):
    """A machine was asked to resume without a handoff pause.

    ``resume()`` continues a job paused at a handoff state, and only
    that. Before any run, after a final state, after ``Done()`` in a
    state that is not a handoff, after an anomaly, and after a stop
    request, the job is over or never started: build a fresh machine
    through the builder for another job.
    """
