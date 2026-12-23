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


machine = Machine("demo", states=[Loading(), Ready()], poll=0)
page = {"spinner": True, "content": False}
print(machine.run(page, ctx={}).state)
print(machine.evidence)
```

A state matches when every check is true. The types:

- `StateName`: a state's name, a plain alias for `str`, so
  signatures say where a string names a state.
- `Evidence`: one state's named checks, `dict[str, bool]`, keyed
  by check label.
- `Detection`: what `detect()` returns, `bool | Evidence`.
- `ObservedEvidence`: every state's evidence in one observation,
  `dict[StateName, Evidence]`, keyed by state name. That is
  `machine.evidence` above.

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


machine = Machine("send", states=[Form(), Sent()], poll=0)
page = {"screen": "form", "messages": 3}
print(machine.run(page, ctx={}).state)
```

Two things to notice:

- `detect(page, ctx=None)` also reads the context. The page alone
  cannot prove this send landed. The count against the baseline can.
- A typed dataclass as `ctx` keeps the fields honest. A dict works
  for examples. Parametrize the states, `State[Page, Ctx]`, and the
  machine built from them is a `Machine[Page, Ctx]`: a type checker
  then rejects `run()` with the wrong world or context.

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


machine = Machine("oven", states=[Hot(threshold=180)], poll=0)
print(machine.run({"celsius": 200}, ctx={}).state)
```

Full example:
[state_dependencies.py](../examples/state_dependencies.py).

## Read the runtime

`ctx` is yours and the machine never touches it. What only the
machine knows, a state reads through `get_runtime()`: a frozen
snapshot of the cycle now running. The case that pays for it is a
popup that interrupts any screen and must return where it came
from, without bookkeeping in `ctx`:

```python
from expect_observe import Expect, Machine, State, get_runtime


class Login(State):
    name = "login"
    transitions = {"inbox": "signed in", "banner": "banner opened"}

    def detect(self, page):
        return page["screen"] == "login" and not page["banner"]

    def act(self, page, ctx):
        if not page["banner_shown"]:
            page["banner"] = True
            page["banner_shown"] = True
            return Expect("inbox")
        page["screen"] = "inbox"
        return Expect("inbox")


class Banner(State):
    name = "banner"
    transitions = {"*": "close"}

    def detect(self, page):
        return page["banner"]

    def act(self, page, ctx):
        runtime = get_runtime()
        assert runtime.previous is not None
        page["banner"] = False
        return Expect(runtime.previous)


class Inbox(State):
    name = "inbox"
    final = True

    def detect(self, page):
        return page["screen"] == "inbox"


machine = Machine("popup", states=[Login(), Banner(), Inbox()], mode="strict", poll=0)
page = {"screen": "login", "banner": False, "banner_shown": False}
print(machine.run(page, ctx={}).state)
```

The banner declares `transitions = {"*": "close"}`: generic
permission to reach any valid state, because a popup can interrupt
a screen nobody listed. Permission is not intent. `Expect` still
names where this closing aims, `runtime.previous`, and that name
guides tie-breaking on the next observation. In strict mode the
wildcard accepts the intention and the observed destination, while
an expected name that is not a state in the machine still raises
`undeclared`: `"*"` permits any valid destination, never an
invented one. A named transition can sit beside the wildcard, and
its label wins for that destination in diagrams, where the wildcard
itself draws once against an "any state" node instead of an edge to
every state.

The snapshot is a portrait, not the machine: read-only, one per
cycle, and gone when the call returns. Its fields:

- `state`: the state whose `detect()` or `act()` is running.
- `previous`: the last observed state before it, or `None` at the
  start of an execution.
- `expected`: destinations the last action expected, empty when
  nothing was expected.
- `cycle`: cycle number in this stretch of the execution, from 1.
- `acts_in_state`: actions started in the current stay, the
  running one included inside `act()`.
- `seconds_in_state`: seconds since the transition into the state.

`get_runtime()` works in `detect()`, in `act()`, and in helpers
they call, with no parameter threaded through signatures.
Concurrent async machines each see their own snapshot. Outside a
run there is no cycle to describe, and the call raises
`NoActiveRun` instead of inventing one. A state that never calls
it stays pure and testable in isolation.

## Watch the observed state

`machine.on_observe(callback)` is for a watcher that should not
wait for the cycle to finish: every observation reports one
frozen `Observation` to each subscriber after the evidence
is decided and before `act()` runs, final and stopped cycles
included. It carries `machine`, `cycle`, `candidates`,
`evidence`, `expected`, and `near_misses`, names and booleans
only. The candidates are who survived priority, history, and
expectation: empty is an unknown turn, one is the confirmed
state, and several still tied is ambiguous. `kind` reads that
count as `"unknown"`, `"confirmed"`, or `"ambiguous"`, and
`observed` is the confirmed state or `None`, both derived from
the candidates rather than stored beside them. Unknown and
ambiguous turns report too, evidence and near misses attached,
which is where a watcher earns its keep: the lost cycle is the
one worth showing. The observation is the state at inference
time: reobservation before `act()` may still find it gone and
abort the action. Without a subscriber nothing is copied or
built. On `AsyncMachine` it is an async callback, awaited before
the action.

Every `on_*` method works the same way. It returns the function
that unsubscribes the callback, and the subscription stays on the
machine across calls until then. Subscribers are
called in registration order. By default an exception from one is
logged on the `expect_observe` logger and the run goes on. Pass
`suppress=False` to make it stop the run instead: every
subscriber of that event still runs, then `CallbackFailed`, raised
from an `ExceptionGroup` of what the strict subscribers raised,
ends the run, before the action in the case of `on_observe`. On
`AsyncMachine` all subscribers of an event run concurrently with
`asyncio.gather`.

## Observe every cycle

`get_runtime()` is for a state inside the cycle. `on_cycle` is for
the caller after it: every turn of the loop reports one frozen
`Cycle` to each subscriber, unknown, aborted, final, paused, and
anomaly turns included, before the unknown, anomaly, and handoff
events and the pause between cycles.

```python
import io
import json
from dataclasses import asdict

from expect_observe import Expect, Machine, State


class Form(State):
    name = "form"
    transitions = {"sent": "submit"}

    def detect(self, world):
        return {"form shown": world["stage"] == "form"}

    def act(self, world, ctx):
        world["stage"] = "sent"
        return Expect("sent")


class Sent(State):
    name = "sent"
    final = True

    def detect(self, world):
        return world["stage"] == "sent"


journal = io.StringIO()


def write_cycle(cycle):
    journal.write(json.dumps(asdict(cycle)) + "\n")


machine = Machine("demo", states=[Form(), Sent()], poll=0)
machine.on_cycle(write_cycle)
machine.run({"stage": "form"}, ctx={})
print([json.loads(line)["observed"] for line in journal.getvalue().splitlines()])
print([json.loads(line)["outcome"] for line in journal.getvalue().splitlines()])
```

The journal is yours. The library opens no file, picks no format,
and rotates nothing: `write_cycle` above writes JSONL to a buffer,
and an application writes it to its own file, store, or log
pipeline, with whatever retention it wants. A `Cycle` carries
names, booleans, durations, and error type names only, never the
world, the context, or an exception message, so a line is safe to
log by construction.

Its fields:

- `machine`, `cycle`: which machine, and the turn number in this
  stretch of the execution, from 1. Continuing a handoff pause
  renumbers.
- `observed`: the confirmed state, or `None` when none was
  confirmed, as on an unknown or ambiguous turn.
- `matched`: every state whose `detect()` matched, before
  priority, history, and expectation broke the tie. A state that
  lost the tie is still here, unlike `Observation.candidates`.
- `evidence`: named checks from every state at observation. The
  check that failed by one condition names itself, including on
  the turn that went unknown.
- `expected`: destinations the previous action expected when the
  turn started, or `None`.
- `outcome`: what the turn did, as a string a journal line needs
  no formatting for: `"expect:a,b"`, `"stay"`, `"done"`, `"none"`
  when `act()` returned `None`, `"aborted"` when reobservation
  found the state gone and the action never ran, and `None` when
  `act()` did not run at all.
- `detect_ms`: `dict[StateName, float]`, milliseconds per
  detector keyed by state name, reobservation included in the
  observed state's entry. A slow detector names itself.
- `detector_errors`: `dict[StateName, str]`, keyed by state name
  to the exception type name for detectors that raised. A raising
  detector does not match, and now it is not silent.
- `act_ms`: milliseconds `act()` took, or `None`.

The sequence of `evidence` and `expected` lines is enough to
replay the observation decision offline, in a test, without the
world: which states matched, what was expected, and what was
observed are all in the record. There is no replay function; the
recorded data is the format, and the caller builds the replay its
tests need.

Without an `on_cycle` subscriber, nothing is timed, copied, or
built. A journal that must not miss a line subscribes with
`suppress=False`: a failed write then ends the run, loudly, and
that cycle is never reported again. On `AsyncMachine`, `on_cycle`
takes an async callback.

Next: [Browser automation](browser-automation.md).
