"""StateName, Evidence, Detection, and ObservedEvidence type names."""

import asyncio

from expect_observe import (
    AsyncMachine,
    AsyncState,
    Detection,
    Evidence,
    Machine,
    ObservedEvidence,
    State,
    StateName,
)


class Ready(State):
    """Boolean detector: the simple form."""

    name = "ready"
    final = True

    def detect(self, world: dict[str, bool]) -> Detection:
        """Match on one obvious signal."""
        return world["ready"]


class Detailed(State):
    """Named-evidence detector: the diagnostic form."""

    name = "detailed"
    final = True

    def detect(self, world: dict[str, bool]) -> Detection:
        """Match when both named checks hold."""
        evidence: Evidence = {"shown": world["ready"], "enabled": True}
        return evidence


class AsyncReady(AsyncState):
    """Async boolean detector."""

    name = "ready"
    final = True

    async def detect(self, world: dict[str, bool]) -> Detection:
        """Match on one obvious signal."""
        return world["ready"]


def test_type_names_are_plain_aliases() -> None:
    """The names alias the plain shapes they document."""
    name: StateName = "ready"
    evidence: Evidence = {"shown": True}
    detection: Detection = evidence
    observed: ObservedEvidence = {name: evidence}
    assert StateName is str
    assert detection == {"shown": True}
    assert observed["ready"]["shown"] is True


def test_boolean_detection_normalizes_to_one_check_evidence() -> None:
    """A bool becomes evidence named after the state, match unchanged."""
    machine = Machine("demo", states=[Ready()], poll=0)
    assert machine.matched({"ready": True}) == ["ready"]
    observed: ObservedEvidence = machine.evidence
    assert observed == {"ready": {"ready": True}}
    assert machine.matched({"ready": False}) == []
    assert machine.evidence == {"ready": {"ready": False}}


def test_named_evidence_keeps_its_checks() -> None:
    """Evidence passes through with check labels intact."""
    machine = Machine("demo", states=[Detailed()], poll=0)
    assert machine.matched({"ready": False}) == []
    assert machine.evidence == {"detailed": {"shown": False, "enabled": True}}


def test_async_boolean_detection_normalizes_the_same_way() -> None:
    """The async loop shares the normalization through the core."""
    machine = AsyncMachine("demo", states=[AsyncReady()], poll=0)
    found = asyncio.run(machine.matched({"ready": True}))
    assert found == ["ready"]
    assert machine.evidence == {"ready": {"ready": True}}
