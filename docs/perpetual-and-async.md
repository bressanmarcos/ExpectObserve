# Perpetual and async

## Machines that rest

A watcher has no final state. It rests, serves what appears, and
stops when told:

```python
from expect_observe import Machine, State, Stay


class Idle(State):
    name = "idle"
    timeout = None
    transitions = {"idle": "still idle"}

    def detect(self, world):
        return True

    def act(self, world, ctx):
        ctx["ticks"] += 1
        return Stay()


machine = Machine("watch", states=[Idle()], perpetual=True, max_acts_per_state=None)
ctx = {"ticks": 0}
result = machine.run(
    None,
    ctx,
    poll=0,
    max_cycles=None,
    should_stop=lambda: ctx["ticks"] >= 3,
)
print(result.state, ctx["ticks"])
```

- `perpetual=True`: no final state required.
- Resting is legitimate here, so the guards that bound a finite task
  turn off explicitly: `timeout = None`, `max_acts_per_state=None`,
  `max_cycles=None`. Perpetual alone disables nothing.
- `should_stop` is checked after observation, before `act()`. The
  run ends cleanly, or on `Done()`.
- Still one run. To watch again after stopping, build a fresh
  machine.

Full example: [perpetual_watch.py](../examples/perpetual_watch.py).

## The async twin

For worlds with an async API, such as Playwright's async page:

```python
import asyncio

from expect_observe import AsyncMachine, AsyncState, Expect


class Loading(AsyncState):
    name = "loading"
    transitions = {"ready": "loaded"}

    async def detect(self, page):
        return page["screen"] == "loading"

    async def act(self, page, ctx):
        page["screen"] = "ready"
        return Expect("ready")


class Ready(AsyncState):
    name = "ready"
    final = True

    async def detect(self, page):
        return page["screen"] == "ready"


async def main():
    machine = AsyncMachine("demo", states=[Loading(), Ready()])
    result = await machine.run({"screen": "loading"}, ctx={}, poll=0)
    print(result.state)


asyncio.run(main())
```

- `detect()` and `act()` are coroutines. Everything else is the
  same: validation, guards, handoff, unknown grace, store, diagrams.
- Evidence is collected sequentially, so all checks read the same
  logical instant.
- Sync and async states never mix in one machine. The machine
  refuses the mix at build time.
- The five `on_observe`, `on_cycle`, `on_unknown`, `on_anomaly`,
  and `on_terminal` registration methods follow the machine:
  async callables for `AsyncMachine`, plain callables for `Machine`.
  Both default to `wait=False, suppress=True`. Pass `wait=True` to
  await delivery and apply backpressure; pass `wait=True, suppress=False`
  to collect unsuppressed failures. Invalid `wait=False, suppress=False`
  combinations raise `InvalidObserverOptions`.

Full example: [async_login.py](../examples/async_login.py).

Next: [Diagrams and API](diagrams-and-api.md).
