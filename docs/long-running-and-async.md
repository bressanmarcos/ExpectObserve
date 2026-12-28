# Long-running and async

## Machines that rest

A watcher may have no final state. It rests, serves what appears, and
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


ctx = {"ticks": 0}
machine = Machine(
    "watch",
    states=[Idle()],
    max_acts_per_state=None,
    poll=0,
    max_cycles=None,
    should_stop=lambda: ctx["ticks"] >= 3,
)
result = machine.run(None, ctx)
print(result.state, ctx["ticks"])
```

- Resting is legitimate here, so the guards that bound a finite task
  turn off explicitly: `timeout = None`, `max_acts_per_state=None`,
  `max_cycles=None`.
- `should_stop` is checked after a confirmed observation, before `act()`. The
  run ends cleanly there, or when a final state is observed.
- An empty machine only observes unknown. It never checks `should_stop`;
  unknown grace, the resulting anomaly, and `max_cycles` still apply.
- Still one run. To watch again after stopping, build a fresh
  machine.

Full example: [long_running_watch.py](../examples/long_running_watch.py).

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
    machine = AsyncMachine("demo", states=[Loading(), Ready()], poll=0)
    result = await machine.run({"screen": "loading"}, ctx={})
    print(result.state)


asyncio.run(main())
```

- `detect()` and `act()` are coroutines. Everything else is the
  same: validation, guards, handoff, unknown grace, store, diagrams.
- Evidence is collected sequentially, so all checks read the same
  logical instant.
- Sync and async states never mix in one machine. The machine
  refuses the mix at build time.
- The `on_*` subscribers follow the machine: async callbacks for
  `AsyncMachine`, plain ones for `Machine`. On `AsyncMachine` all
  subscribers of an event run concurrently with `asyncio.gather`.

Full example: [async_login.py](../examples/async_login.py).

Next: [Diagrams and API](diagrams-and-api.md).
