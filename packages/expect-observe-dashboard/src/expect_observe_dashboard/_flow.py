"""Observed flow: last transition, expected edges, and dynamic edges.

The store keeps executions. This module applies the library rule to
the records of one execution: a move is dynamic when it is outside
the declared transitions, the wildcard permission, and a priority
crossing. Without a snapshot, every observed move the previous
outcome did not expect is dynamic.
"""

from collections import deque
from typing import Any, Protocol


class _FlowRun(Protocol):
    """Execution fields the flow rules read and update."""

    machine: str
    snapshot: dict[str, Any] | None
    records: deque[dict[str, Any]]
    dynamic: dict[tuple[str, str], int]
    expected_edges: set[tuple[str, str]]
    last_transition: dict[str, Any] | None
    last_confirmed: dict[str, Any] | None
    last_seq: int


def accept(run: _FlowRun, envelope: Any) -> bool:
    """Append one envelope, deriving edges from the flow."""
    if not isinstance(envelope, dict):
        return False
    seq = envelope.get("seq")
    record = envelope.get("record")
    if not isinstance(seq, int) or isinstance(seq, bool):
        return False
    if not isinstance(record, dict):
        return False
    if (
        seq == run.last_seq
        and run.records
        and (run.records[-1].get("record") or {}).get("phase") == "observed"
        and record.get("phase") == "complete"
    ):
        observation = run.records[-1].get("record") or {}
        record.setdefault("candidates", observation.get("candidates"))
        run.records[-1] = envelope
        if isinstance(record.get("observed"), str):
            run.last_confirmed = record
        source = _confirmed_before(run, seq)
        target = record.get("observed")
        if isinstance(source, str) and isinstance(target, str) and source != target:
            run.last_transition = {
                "source": source,
                "target": target,
                "seq": seq,
            }
        return True
    if seq <= run.last_seq:
        return False
    contiguous = bool(run.records) and seq == run.last_seq + 1
    run.records.append(envelope)
    target = record.get("observed")
    if contiguous and isinstance(target, str):
        source_record = run.last_confirmed
        source = source_record.get("observed") if source_record else None
        if isinstance(source, str) and source != target:
            run.last_transition = {
                "source": source,
                "target": target,
                "seq": seq,
            }
        if source_record is not None:
            _derive(run, source_record, record)
    if isinstance(target, str):
        run.last_confirmed = record
    run.last_seq = seq
    return True


def _confirmed_before(run: _FlowRun, seq: int) -> str | None:
    """Last confirmed state before this sequence, if the chain holds."""
    expected = seq - 1
    for envelope in reversed(list(run.records)[:-1]):
        if envelope.get("seq") != expected:
            return None
        observed = (envelope.get("record") or {}).get("observed")
        if isinstance(observed, str):
            return observed
        expected -= 1
    return None


def _derive(run: _FlowRun, previous: dict[str, Any], record: dict[str, Any]) -> None:
    """Record expected and dynamic edges between two records."""
    source = previous.get("observed")
    outcome = previous.get("outcome")
    if isinstance(source, str) and isinstance(outcome, str):
        if outcome.startswith("expect:"):
            for target in outcome.removeprefix("expect:").split(","):
                if target:
                    run.expected_edges.add((source, target))
        elif outcome == "stay":
            run.expected_edges.add((source, source))
    target = record.get("observed")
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


def observed_snapshot(run: _FlowRun) -> dict[str, Any]:
    """Graph portrait derived from records alone, with no snapshot."""
    states: dict[str, dict[str, Any]] = {}

    def note(name: Any) -> None:
        if isinstance(name, str) and name:
            states.setdefault(name, {"name": name, "final": False, "handoff": False})

    for envelope in run.records:
        record = envelope.get("record") or {}
        for name in record.get("evidence") or {}:
            note(name)
        for name in _tied(record):
            note(name)
        note(record.get("observed"))
        for name in record.get("expected") or ():
            note(name)
    return {
        "machine": run.machine,
        "states": list(states.values()),
        "transitions": [
            {"source": source, "target": target, "label": ""}
            for source, target in sorted(run.expected_edges)
            if source in states and target in states
        ],
    }


def last_label(latest: dict[str, Any] | None) -> str | None:
    """The label the execution list shows for the latest record."""
    if latest is None:
        return None
    if latest.get("observed"):
        return latest["observed"]
    return "ambiguous" if len(_tied(latest)) > 1 else "unknown"


def _tied(record: dict[str, Any]) -> list[Any]:
    """States still tied on this turn, as far as the page can tell.

    ``candidates`` comes from the observation. A reporter fed only
    ``on_cycle`` never sends one, and then every matched state stands
    in for the tie.
    """
    candidates = record.get("candidates")
    if candidates is None:
        candidates = record.get("matched")
    return list(candidates or ())
