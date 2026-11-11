# Your first machine

A state is a class. It answers two questions: am I here, and what do
I do here?

```python
from expect_observe import Done, Machine, State


class Closed(State):
    name = "closed"
    transitions = {"open": "opened"}

    def detect(self, door):
        return not door["open"]

    def act(self, door, ctx):
        door["open"] = True
        return Done()


class Open(State):
    name = "open"
    final = True

    def detect(self, door):
        return door["open"]


machine = Machine("door", states=[Closed(), Open()])
print(machine.run({"open": False}, ctx={}, poll=0).state)
```

It prints `open`. The pieces:

- `name` identifies the state. Required, unique.
- `detect(world)` reports whether the world is in this state. Here
  the world is a dict. In real code it is your page, robot, or file.
  The framework only hands it to your states.
- `act(world, ctx)` does the work.
- `transitions` declares where this state can go, with a label per
  target for diagrams.
- `final = True` ends the job when the state is observed.

## Expect, Stay, Done

`act()` returns one of three outcomes:

```python
from expect_observe import Expect, Machine, State, Stay


class Waiting(State):
    name = "waiting"
    transitions = {"waiting": "still waiting", "ready": "arrived"}

    def detect(self, world):
        return world["screen"] == "waiting"

    def act(self, world, ctx):
        if not world.get("confirmed"):
            world["confirmed"] = True
            return Stay()
        world["screen"] = "ready"
        return Expect("ready")


class Ready(State):
    name = "ready"
    final = True

    def detect(self, world):
        return world["screen"] == "ready" and world.get("confirmed")


machine = Machine("wait", states=[Waiting(), Ready()])
world = {"screen": "waiting"}
print(machine.run(world, ctx={}, poll=0).state)
```

- `Expect("ready")`: I aimed there. The next cycle observes and
  confirms, or finds something else and follows that instead.
- `Stay()`: I am still working here. Observe again.
- `Done()`: my work is finished. In a handoff state it pauses, see
  [Pause for a human](handoff.md). Elsewhere it ends the job.

When several states match at once, history and expectation break
the tie. When no tie-break closes it, the machine raises an
`ambiguous` anomaly instead of guessing. See
[When nothing matches](unknown-and-guards.md).

## One machine, one job

```python
from expect_observe import Machine, MachineAlreadyRan, State


class Done_(State):
    name = "done"
    final = True

    def detect(self, world):
        return True


def build_machine():
    return Machine("job", states=[Done_()])


machine = build_machine()
print(machine.run(None, ctx={}, poll=0).state)
try:
    machine.run(None, ctx={}, poll=0)
except MachineAlreadyRan:
    print("build a fresh one")
print(build_machine().run(None, ctx={}, poll=0).state)
```

A builder function assembles a fresh machine per job. What earlier
jobs learned survives in the store, not in the machine. See
[the store](unknown-and-guards.md#the-store).

Next: [Evidence and context](evidence-and-context.md).
