"""Observed flow: last transition, expected edges, and dynamic edges.

The store keeps executions. This module applies the library rule to
the cycles of one execution: a move is dynamic when it is outside
the declared transitions, the wildcard permission, and a priority
crossing. Without a snapshot, every observed move the previous
outcome did not expect is dynamic.
"""

from collections import deque
from typing import Any, Protocol


class FlowRun(Protocol):
    """Execution fields the flow rules read and update."""

    machine: str
    snapshot: dict[str, Any] | None
    cycles: deque[dict[str, Any]]
    dynamic: dict[tuple[str, str], int]
    expected_edges: set[tuple[str, str]]
    last_transition: dict[str, Any] | None
    last_confirmed: dict[str, Any] | None
    last_seq: int


def accept(run: FlowRun, envelope: Any) -> bool:
    """Append one envelope, deriving edges from the flow."""
    if not isinstance(envelope, dict):
        return False
    seq = envelope.get("seq")
    cycle = envelope.get("cycle")
    if not isinstance(seq, int) or isinstance(seq, bool):
        return False
    if not isinstance(cycle, dict):
        return False
    if (
        seq == run.last_seq
        and run.cycles
        and (run.cycles[-1].get("cycle") or {}).get("phase") == "observed"
        and cycle.get("phase") == "complete"
    ):
        run.cycles[-1] = envelope
        if isinstance(cycle.get("observed"), str):
            run.last_confirmed = cycle
        source = confirmed_before(run, seq)
        target = cycle.get("observed")
        if isinstance(source, str) and isinstance(target, str) and source != target:
            run.last_transition = {
                "source": source,
                "target": target,
                "seq": seq,
            }
        return True
    if seq <= run.last_seq:
        return False
    contiguous = bool(run.cycles) and seq == run.last_seq + 1
    run.cycles.append(envelope)
    target = cycle.get("observed")
    if contiguous and isinstance(target, str):
        source_cycle = run.last_confirmed
        source = source_cycle.get("observed") if source_cycle else None
        if isinstance(source, str) and source != target:
            run.last_transition = {
                "source": source,
                "target": target,
                "seq": seq,
            }
        if source_cycle is not None:
            derive(run, source_cycle, cycle)
    if isinstance(target, str):
        run.last_confirmed = cycle
    run.last_seq = seq
    return True


def confirmed_before(run: FlowRun, seq: int) -> str | None:
    """Last confirmed state before this sequence, if the chain holds."""
    expected = seq - 1
    for envelope in reversed(list(run.cycles)[:-1]):
        if envelope.get("seq") != expected:
            return None
        observed = (envelope.get("cycle") or {}).get("observed")
        if isinstance(observed, str):
            return observed
        expected -= 1
    return None


def derive(run: FlowRun, previous: dict[str, Any], cycle: dict[str, Any]) -> None:
    """Record expected and dynamic edges between two cycles."""
    source = previous.get("observed")
    outcome = previous.get("outcome")
    if isinstance(source, str) and isinstance(outcome, str):
        if outcome.startswith("expect:"):
            for target in outcome.removeprefix("expect:").split(","):
                if target:
                    run.expected_edges.add((source, target))
        elif outcome == "stay":
            run.expected_edges.add((source, source))
    target = cycle.get("observed")
    if not isinstance(source, str) or not isinstance(target, str):
        return
    if source == target or (source, target) in run.expected_edges:
        return
    if run.snapshot is None:
        key = (source, target)
        run.dynamic[key] = run.dynamic.get(key, 0) + 1
        return
    states = {
        state.get("name"): state
        for state in run.snapshot.get("states", [])
        if isinstance(state, dict)
    }
    origin = states.get(source)
    if origin is None or target not in states:
        return
    declared = {
        (edge.get("source"), edge.get("target"))
        for edge in run.snapshot.get("transitions", [])
        if isinstance(edge, dict)
    }
    if (source, target) in declared or (source, "*") in declared:
        return
    if origin.get("priority", 0) != states[target].get("priority", 0):
        return
    key = (source, target)
    run.dynamic[key] = run.dynamic.get(key, 0) + 1


def observed_snapshot(run: FlowRun) -> dict[str, Any]:
    """Graph portrait derived from cycles alone, with no snapshot."""
    states: dict[str, dict[str, Any]] = {}

    def note(name: Any, checks: Any = ()) -> None:
        if not isinstance(name, str) or not name:
            return
        state = states.setdefault(
            name,
            {
                "name": name,
                "label": "",
                "checks": [],
                "priority": 0,
                "final": False,
                "handoff": False,
            },
        )
        for check in checks if isinstance(checks, dict) else ():
            if check not in state["checks"]:
                state["checks"].append(check)

    for envelope in run.cycles:
        cycle = envelope.get("cycle") or {}
        for name, evidence in (cycle.get("evidence") or {}).items():
            note(name, evidence)
        for name in cycle.get("candidates") or ():
            note(name)
        note(cycle.get("observed"))
        for name in cycle.get("expected") or ():
            note(name)
    return {
        "machine": run.machine,
        "mode": None,
        "perpetual": False,
        "near_miss_max_missing": 1,
        "states": list(states.values()),
        "transitions": [
            {"source": source, "target": target, "label": ""}
            for source, target in sorted(run.expected_edges)
            if source in states and target in states
        ],
    }


def last_label(cycles: deque[dict[str, Any]]) -> tuple[Any, str | None]:
    """Last observed name and the label the execution list shows."""
    latest = cycles[-1]["cycle"] if cycles else {}
    observed = latest.get("observed")
    candidates = latest.get("candidates") or []
    if observed:
        return observed, observed
    if len(candidates) > 1:
        return observed, "ambiguous"
    if cycles:
        return observed, "unknown"
    return observed, None
