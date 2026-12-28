# Your first machine

A state is a class. It answers two questions: am I here, and what do
I do here?

```python
from expect_observe import Expect, Machine, State


class Closed(State):
    transitions = {"Open": "opened"}

    def detect(self, door):
        return not door["open"]

    def act(self, door, ctx):
        door["open"] = True
        return Expect("Open")


class Open(State):
    final = True

    def detect(self, door):
        return door["open"]


machine = Machine("door", states=[Closed(), Open()], poll=0)
print(machine.run({"open": False}, ctx={}).state)  # Open
```

It prints `Open`. The pieces:

- `name` identifies the state and must be unique. By default it is
  the exact concrete class name, so `HomePage` stays `HomePage`.
  `label` defaults to the resolved name, including an instance-level
  name override. Set either field explicitly to override its default.
- `detect(world)` reports whether the world is in this state. Here
  the world is a dict. In real code it is your page, robot, or file.
  The framework only hands it to your states.
- `act(world, ctx)` does the work.
- `transitions` declares where this state can go, with a label per
  target for diagrams.
- `final = True` ends the execution when the state is observed. A
  final state has no `act()`: declaring one raises `ValueError`.

## What act() returns

`act()` returns an `Outcome`: `Expect`, `Stay`, or `None`.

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


machine = Machine("wait", states=[Waiting(), Ready()], poll=0)
world = {"screen": "waiting"}
print(machine.run(world, ctx={}).state)  # ready
```

| Return | Intention |
| --- | --- |
| `Expect("ready")` | I aimed there. The next cycle observes and confirms, or finds something else. |
| `Expect("inbox", "error")` | A branch: either destination confirms. `Expect("inbox") \| Expect("error")` is the same value. |
| `Stay()` | Sugar for `Expect(current_state)`: I expect to still be here, with the tie-breaking bias and self-edge that implies. |
| `None`, or no return | Nothing is expected. The action was self-contained, and any destination is accepted. Closing a popup is this case. |

An outcome is only an intention, checked by the next observation.
Nothing `act()` returns ends or pauses the execution: observing a
`final` state ends it, and observing a `handoff` state pauses it,
see [Pause for a human](handoff.md). To finish, act so the world
reaches the final state and expect it.

A login is a branch, so the expectation names both destinations:

```python
from expect_observe import Expect, Machine, State


class Login(State):
    name = "login"
    transitions = {"inbox": "accepted", "error": "rejected"}

    def detect(self, world):
        return world["screen"] == "login"

    def act(self, world, ctx):
        world["screen"] = "error" if world["bad_password"] else "inbox"
        return Expect("inbox") | Expect("error")


class Inbox(State):
    name = "inbox"
    final = True

    def detect(self, world):
        return world["screen"] == "inbox"


class Error(State):
    name = "error"
    final = True

    def detect(self, world):
        return world["screen"] == "error"


machine = Machine("login", states=[Login(), Inbox(), Error()], mode="strict", poll=0)
world = {"screen": "login", "bad_password": True}
print(machine.run(world, ctx={}).state)  # error
```

It prints `error`. Strict mode is a contract about destinations:
after `Expect` or `Stay`, landing outside both the expected set and
the declared `transitions` raises `undeclared`. Staying put, or
taking a declared branch the expectation did not name, is accepted:
expectation is not a promise of arrival, and timeout and act budget
charge for waiting. A state that can legitimately go anywhere, a
popup returning to whichever screen it interrupted, declares
`transitions = {"*": "close"}`: generic permission covering any
valid destination, while `Expect` still names the intended one for
tie-breaking, and an invented name still fails. After `None` any
destination is accepted, because nothing was expected. Lenient mode
records an undeclared destination as a dynamic transition and
follows reality instead.

When several states match at once, history and expectation break
the tie. When no tie-break closes it, the machine raises an
`ambiguous` anomaly instead of guessing. See
[When nothing matches](unknown-and-guards.md).

## One machine, one execution

```python
from expect_observe import Machine, MachineAlreadyRan, State


class Complete(State):
    name = "complete"
    final = True

    def detect(self, world):
        return True


def build_machine():
    return Machine("job", states=[Complete()], poll=0)


machine = build_machine()
print(machine.run(None, ctx={}).state)
try:
    machine.run(None, ctx={})
except MachineAlreadyRan:
    print("build a fresh one")
print(build_machine().run(None, ctx={}).state)
```

A builder function assembles a fresh machine per execution. What earlier
executions learned survives in the store, not in the machine. See
[the store](unknown-and-guards.md#the-store).

## Step by step

To debug, `step()` runs the same execution one step at a time.
Each call finishes what the previous one left, usually the action
of the state it stopped in, then observes until a state is
confirmed and stops right before its `act()`. It returns `None`
while stopped between steps, and `Finished` or `Paused` when the
execution ends or pauses, as `run()` does.

```python
from expect_observe import Expect, Machine, State


class Form(State):
    name = "form"
    transitions = {"sent": "submit"}

    def detect(self, world):
        return world["stage"] == "form"

    def act(self, world, ctx):
        print("submitting")
        world["stage"] = "sent"
        return Expect("sent")


class Sent(State):
    name = "sent"
    final = True

    def detect(self, world):
        return world["stage"] == "sent"


machine = Machine("steps", states=[Form(), Sent()], poll=0)
world = {"stage": "form"}
# Observes form and stops before submitting.
print(machine.step(world, {}))  # None
# Submits, observes sent, and the execution ends.
print(machine.step(world, {}))  # Finished(state='sent', unknown_episodes=())
```

Between calls the world and the context are yours to inspect or
change; the reobservation before the action catches a world that
left the state the call stopped in. A call keeps observing through
unknown cycles until a state is confirmed. Pass
`only_valid_states=False` to stop after every observation instead,
unknown ones included, and before an anomaly the observation earned
raises. `run()` continues a stepped execution at full speed, and a
handoff pause continues through either call.

Next: [Evidence and context](evidence-and-context.md).
