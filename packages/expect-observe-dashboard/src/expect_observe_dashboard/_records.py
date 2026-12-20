"""Page records built from the core callbacks.

``on_observe`` delivers an ``Observation`` and ``on_cycle`` delivers
a ``Cycle``. The page reads one record shape, so each callback value
is copied into that shape before it is queued. No machine object
enters this module.
"""

from dataclasses import asdict
from typing import Any

from expect_observe import Cycle, Observation

Record = dict[str, Any]
"""One observation or finished cycle, already plain JSON data."""


def observation_record(observation: Observation) -> Record:
    """Turn one observation into the page's record shape.

    The action has not run, so ``outcome`` stays empty and
    ``phase`` is ``observed``. The finished cycle later replaces
    this same turn.
    """
    return {
        "machine": observation.machine,
        "cycle": observation.cycle,
        "observed": observation.observed,
        "candidates": list(observation.candidates),
        "evidence": {
            name: dict(checks) for name, checks in observation.evidence.items()
        },
        "expected": (
            list(observation.expected) if observation.expected is not None else None
        ),
        "outcome": None,
        "detect_ms": {},
        "detector_errors": {},
        "act_ms": None,
        "phase": "observed",
    }


def cycle_record(cycle: Cycle) -> Record:
    """Turn one finished cycle into the page's record shape.

    A cycle carries every state that matched, not the states still
    tied, so ``candidates`` is left out here: the flow copies it from
    the observation this cycle replaces.
    """
    record = asdict(cycle)
    record["phase"] = "complete"
    return record
