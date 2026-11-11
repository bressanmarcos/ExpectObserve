# Evidence and context

Bool first. Named evidence when a failed check should stay readable.

```python
from expect_observe import Expect, Machine, State


class Loading(State):
    name = "loading"
    checks = ("spinner visible", "content hidden")
    transitions = {"ready": "spinner gone"}

    def detect(self, page):
        return {
            "spinner visible": page["spinner"],
            "content hidden": not page["content"],
        }

    def act(self, page, ctx):
        page["spinner"] = False
        page["content"] = True
        return Expect("ready")


class Ready(State):
    name = "ready"
    checks = ("spinner hidden", "content visible")
    final = True

    def detect(self, page):
        return {
            "spinner hidden": not page["spinner"],
            "content visible": page["content"],
        }


machine = Machine("demo", states=[Loading(), Ready()])
page = {"spinner": True, "content": False}
print(machine.run(page, ctx={}, poll=0).state)
print(machine.evidence)
```

A state matches when every check is true. The types:

- `Evidence`: one state's named checks, `dict[str, bool]`.
- `Detection`: what `detect()` returns, `bool | Evidence`.
- `ObservedEvidence`: every state's evidence in one observation.
  That is `machine.evidence` above.

When a page changes and evidence stops matching, the failing check
names itself in logs, unknown episodes, and anomalies. That is the
whole point of naming them.

## Pass data through ctx

`ctx` is your run context. Every `act()` receives it, and states may
mutate it to pass data along:

```python
from expect_observe import Expect, Machine, State


class Form(State):
    name = "form"
    transitions = {"sent": "submitted"}

    def detect(self, page):
        return page["screen"] == "form"

    def act(self, page, ctx):
        ctx["baseline"] = page["messages"]
        page["messages"] += 1
        page["screen"] = "sent"
        return Expect("sent")


class Sent(State):
    name = "sent"
    final = True

    def detect(self, page, ctx=None):
        ctx = ctx or {}
        return "baseline" in ctx and page["messages"] > ctx["baseline"]


machine = Machine("send", states=[Form(), Sent()])
page = {"screen": "form", "messages": 3}
print(machine.run(page, ctx={}, poll=0).state)
```

Two things to notice:

- `detect(page, ctx=None)` also reads the context. The page alone
  cannot prove this send landed. The count against the baseline can.
- A typed dataclass as `ctx` keeps the fields honest. A dict works
  for examples.

## Dependencies through self

State instances are created once per machine, so `__init__`
dependencies live on `self`:

```python
from expect_observe import Machine, State


class Hot(State):
    name = "hot"
    final = True

    def __init__(self, threshold):
        self.threshold = threshold

    def detect(self, sensor):
        return sensor["celsius"] >= self.threshold


machine = Machine("oven", states=[Hot(threshold=180)])
print(machine.run({"celsius": 200}, ctx={}, poll=0).state)
```

Full example:
[state_dependencies.py](../examples/state_dependencies.py).

Next: [Browser automation](browser-automation.md).
