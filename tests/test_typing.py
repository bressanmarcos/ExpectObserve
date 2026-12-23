"""Machines carry the world and context types of their states."""

import asyncio
from dataclasses import dataclass
from typing import assert_type

from expect_observe import AsyncMachine, AsyncState, Finished, Machine, State


@dataclass
class Page:
    screen: str


class Done(State[Page, dict[str, str]]):
    name = "done"
    final = True

    def detect(self, world: Page) -> bool:
        return world.screen == "done"


class AsyncDone(AsyncState[Page, dict[str, str]]):
    name = "done"
    final = True

    async def detect(self, world: Page) -> bool:
        return world.screen == "done"


def test_machine_infers_world_and_context_from_its_states() -> None:
    machine = Machine("typed", states=[Done()], poll=0)
    assert_type(machine, Machine[Page, dict[str, str]])
    assert machine.run(Page("done"), {}) == Finished("done")


def test_async_machine_infers_world_and_context_from_its_states() -> None:
    machine = AsyncMachine("typed", states=[AsyncDone()], poll=0)
    assert_type(machine, AsyncMachine[Page, dict[str, str]])
    assert asyncio.run(machine.run(Page("done"), {})) == Finished("done")
