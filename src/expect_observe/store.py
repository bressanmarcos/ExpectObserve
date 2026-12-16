"""Persistence of observed transitions and unknown episodes.

The store is one optional JSON file. What a job learned about
observed transitions survives machine recreation through it, so
diagrams keep showing dynamic edges and unknown episodes.
"""

import json
import time
from pathlib import Path
from typing import Any

from expect_observe.state import (
    _StateDefinition,
    crosses_priority,
    transition_allows,
)
from expect_observe.types import ObservedEntry, StateName


class _Store:
    """Observed transitions and unknown episodes, optionally on disk."""

    def __init__(self, path: str | Path | None) -> None:
        """Load what a previous job recorded, if a store is configured."""
        self.path = path
        self.observed: dict[tuple[StateName, StateName], ObservedEntry] = (
            self._load_observed()
        )
        self.unknown_episodes: list[dict[str, Any]] = self._load_unknown_episodes()

    def record(
        self, src: StateName, dst: StateName, states: dict[StateName, _StateDefinition]
    ) -> None:
        """Record an observed transition and persist it if configured."""
        key = (src, dst)
        entry = self.observed.get(key, {"count": 0})
        entry["count"] += 1
        entry["last_seen"] = time.time()
        entry["dynamic"] = not transition_allows(
            states[src], dst
        ) and not crosses_priority(states, src, dst)
        self.observed[key] = entry
        self.save()

    def save(self) -> None:
        """Persist observed transitions and unknown episodes."""
        if self.path:
            raw: dict[str, Any] = {
                f"{f}->{t}": v for (f, t), v in self.observed.items()
            }
            if self.unknown_episodes:
                raw["_unknown_episodes"] = self.unknown_episodes
            Path(self.path).write_text(json.dumps(raw, indent=2), encoding="utf-8")

    def unknown_previous(
        self, states: dict[StateName, _StateDefinition]
    ) -> set[StateName]:
        """Previous states that led into a stored unknown episode."""
        return {
            str(episode["previous"])
            for episode in self.unknown_episodes
            if episode.get("previous") in states
        }

    def _load_observed(self) -> dict[tuple[StateName, StateName], ObservedEntry]:
        """Load observed transitions from the store, if it exists."""
        if self.path and Path(self.path).exists():
            raw = json.loads(Path(self.path).read_text(encoding="utf-8"))
            observed: dict[tuple[StateName, StateName], ObservedEntry] = {}
            for key, value in raw.items():
                if key == "_unknown_episodes":
                    continue
                src, dst = key.split("->")
                observed[(src, dst)] = value
            return observed
        return {}

    def _load_unknown_episodes(self) -> list[dict[str, Any]]:
        """Load stored unknown episodes for the dashed diagram node."""
        if self.path and Path(self.path).exists():
            raw = json.loads(Path(self.path).read_text(encoding="utf-8"))
            episodes = raw.get("_unknown_episodes", [])
            if isinstance(episodes, list):
                return [e for e in episodes if isinstance(e, dict)]
        return []
