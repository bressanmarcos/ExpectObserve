# Pause for a human

Some screens need a person: a one-time code, an approval, a captcha
you solve yourself. Declare the pause. The caller owns the channel.

A pause is observed, like the end of an execution: observing a
`handoff = True` state pauses the execution before any action, the
way observing a `final` state ends it. Neither kind of state has an
`act()`. A screen that waits for input is therefore two states, one
for "the input is missing" and one for "the input is here, use it".
The detector tells them apart by reading the context:

```python
from expect_observe import Expect, Machine, State


class CodeNeeded(State):
    name = "code_needed"
    label = "Waiting for the one-time code"
    transitions = {"code_ready": "code supplied"}
    handoff = True

    def detect(self, page, ctx):
        return page["screen"] == "code" and not ctx["code"]


class CodeReady(State):
    name = "code_ready"
    transitions = {"inbox": "code accepted"}

    def detect(self, page, ctx):
        return page["screen"] == "code" and bool(ctx["code"])

    def act(self, page, ctx):
        page["screen"] = "inbox"
        return Expect("inbox")


class Inbox(State):
    name = "inbox"
    final = True

    def detect(self, page):
        return page["screen"] == "inbox"


machine = Machine("login", states=[CodeNeeded(), CodeReady(), Inbox()], poll=0)
page = {"screen": "code"}
ctx = {"code": None}
paused = machine.run(page, ctx)
print(paused.state)  # code_needed
ctx["code"] = "000000"
print(machine.run(page, ctx).state)  # inbox
```

- `handoff = True`: observing the state pauses the execution. Its
  `name` and `label` say what is missing; there is nothing else to
  declare.
- `run()` returns `Paused(state, unknown_episodes)`. `Finished` means
  the execution ended. The result type tells you which happened.
- Supply what is needed, then `run()` again continues the same
  execution on the same state instances. It observes again, so the
  sibling state that acts is found. Budgets and clocks restart.
- Once the execution ended, `run()` raises `MachineAlreadyRan`.

The detector reads `ctx`, and that is your code reading your data.
The framework only passes the context through; it never looks
inside it.

## Resolve inside the call

When the caller can answer right away, an `on_handoff` subscriber
resolves the pause without returning:

```python
from expect_observe import Expect, Machine, State


class CodeNeeded(State):
    name = "code_needed"
    transitions = {"code_ready": "code supplied"}
    handoff = True

    def detect(self, page, ctx):
        return page["screen"] == "code" and not ctx["code"]


class CodeReady(State):
    name = "code_ready"
    transitions = {"inbox": "code accepted"}

    def detect(self, page, ctx):
        return page["screen"] == "code" and bool(ctx["code"])

    def act(self, page, ctx):
        page["screen"] = "inbox"
        return Expect("inbox")


class Inbox(State):
    name = "inbox"
    final = True

    def detect(self, page):
        return page["screen"] == "inbox"


ctx = {"code": None}


def collect_code(paused):
    print("paused:", paused.state)
    ctx["code"] = "000000"
    return True


machine = Machine("login", states=[CodeNeeded(), CodeReady(), Inbox()], poll=0)
machine.on_handoff(collect_code)
result = machine.run({"screen": "code"}, ctx)
print(result.state)  # inbox
```

Return `True` to continue, `False` to stay paused. With several
subscribers, any one returning `True` continues, and the machine
observes again. The machine declares the pause only: channel, wait,
and approval policy belong to the caller. Full example:
[login_with_code.py](../examples/login_with_code.py).

## Pausing on a program decision

Sometimes nothing on screen changes, but your program decides it
needs a person: a payment above a limit, a record the rules flag.
Put the fact the decision rests on in the context, and give the
handoff state a higher `priority` than the state it overlaps:

```python
from expect_observe import Expect, Machine, State


class Checkout(State):
    name = "checkout"
    transitions = {"paid": "paid", "approval_needed": "over the limit"}

    def detect(self, page, ctx):
        return page["screen"] == "checkout"

    def act(self, page, ctx):
        page["screen"] = "paid"
        return Expect("paid")


class ApprovalNeeded(State):
    name = "approval_needed"
    label = "Amount over the limit, approval missing"
    priority = 10
    transitions = {"checkout": "approved"}
    handoff = True

    def detect(self, page, ctx):
        over = ctx["amount"] > ctx["limit"]
        return page["screen"] == "checkout" and over and not ctx["approved"]


class Paid(State):
    name = "paid"
    final = True

    def detect(self, page):
        return page["screen"] == "paid"


machine = Machine("pay", states=[Checkout(), ApprovalNeeded(), Paid()], poll=0)
page = {"screen": "checkout"}
ctx = {"amount": 900, "limit": 500, "approved": False}
print(machine.run(page, ctx).state)  # approval_needed
ctx["approved"] = True
print(machine.run(page, ctx).state)  # paid
```

The context holds facts (the amount, the limit, the approval), not
commands like "pause now". The handoff state describes what is
missing, and `priority` makes it win over `checkout` while it
matches. Once the fact changes, the same observation finds
`checkout` again.

Next: [When nothing matches](unknown-and-guards.md).
