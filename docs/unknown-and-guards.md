# When nothing matches

Between one screen disappearing and the next appearing, no state
matches. On a fast dev network you may never see that instant. On a
slow production network you will.

```python
from expect_observe import Expect, Machine, State


class PageA(State):
    name = "page_a"
    transitions = {"page_b": "navigated"}

    def detect(self, page):
        return page["screen"] == "a"

    def act(self, page, ctx):
        page["screen"] = "between"
        return Expect("page_b")


class PageB(State):
    name = "page_b"
    final = True

    def detect(self, page):
        if page["screen"] == "between":
            page["screen"] = "b"
            return False
        return page["screen"] == "b"


episodes = []
machine = Machine("nav", states=[PageA(), PageB()], poll=0)
machine.on_unknown(episodes.append)
result = machine.run({"screen": "a"}, ctx={})
print(result.state, len(episodes), len(result.unknown_episodes))
```

- Up to `unknown_grace_cycles` cycles with no match are ridden
  through. Default 3, zero disables.
- Each episode is declared once. Each `on_unknown` subscriber
  receives an `UnknownState`: previous state, expected state,
  cycles, evidence, and an explanatory message. Without a
  subscriber, the same message
  warns on the `expect_observe` logger. Silence is never the default.
- Past grace, the `unknown` anomaly raises with the evidence.
- Episodes are summarized in `Finished.unknown_episodes` and
  `Paused.unknown_episodes`.

`on_unknown` is also the moment to capture the world: screenshot and
HTML for a page, a register dump for hardware. Capture fast, the
subscriber runs inside the grace window.

Model the loading moment when you can. Grace is tolerance for the
moment you did not model, and it delays real failure detection by
the same window. Choose the number on purpose.

## Anomalies

Divergence is named, never guessed:

| Kind | Meaning |
| --- | --- |
| `unknown` | No state matched past the grace cycles. |
| `ambiguous` | Several states matched and no tie-break closed it. |
| `undeclared` | Strict mode: an `Expect` naming an undeclared or unknown target, or observation after `Expect` or `Stay` landing outside both the expected set and the declared transitions. A `"*"` transition permits any valid destination, so only an invented name fails under it. After `None` any destination is accepted. |
| `timeout` | A state stayed past its `timeout`. |
| `act_budget` | Too many `act()` calls in one continuous stay. |
| `max_cycles` | The execution exceeded its cycle budget. |

`Anomaly` carries `kind` and `detail`, evidence included.

## Near misses

An `unknown` anomaly also names the states that almost matched,
so the diagnosis does not start by scanning the raw evidence of
every state:

```python
from expect_observe import Anomaly, Expect, Machine, State


class LoginForm(State):
    name = "login_form"
    transitions = {"inbox": "submitted"}

    def detect(self, world):
        return {
            "email_visible": world["email"],
            "submit_visible": world["submit"],
        }

    def act(self, world, ctx):
        return Expect("inbox")


class Inbox(State):
    name = "inbox"
    final = True

    def detect(self, world):
        return {"list_visible": world["inbox"]}


machine = Machine("mail", states=[LoginForm(), Inbox()], unknown_grace_cycles=0, poll=0)
try:
    machine.run({"email": True, "submit": False, "inbox": False}, ctx={})
except Anomaly as anomaly:
    print(anomaly.kind, anomaly.near_misses)
```

The form held one check and failed one, so it is named with the
label that did not hold: `login_form` is missing
`submit_visible`. That one line separates a wrong guard from a
changed world from a signal that has not arrived yet, and each
asks for a different fix. A log line or a regression assert can
carry the summary instead of the whole evidence mapping.

- A near miss held at least one named check. Nothing held is no
  relation to the observed reality, and a plain boolean detector,
  normalized to one check, is never near.
- `near_miss_max_missing` sets the sensitivity: the most failed
  checks a named state may carry. Default 1, raise it for more
  context, zero turns the summary off.
- `ambiguous` anomalies carry near misses too, for the states
  beside the tie. Other kinds carry an empty tuple.
- Fewest missing first, declaration order breaking ties.

## Guards

Every guard is explicit, and each turns off by name:

- `timeout` per state, default 120 seconds, `None` off.
- `max_acts_per_state`, default 20, `None` off.
- `max_cycles` on the machine, default 1000, `None` off. It counts
  every cycle of the execution, across handoff pauses and steps.
- `unknown_grace_cycles`, default 3, zero off.
- `near_miss_max_missing`, default 1, zero off. Not a guard: it
  only sizes the near-miss summary on observation anomalies.

## Declared and dynamic transitions

```python
from expect_observe import Expect, Machine, State


class Form(State):
    name = "form"
    transitions = {"success": "submitted"}

    def detect(self, page):
        return page["screen"] == "form"

    def act(self, page, ctx):
        page["screen"] = "validation_error"
        return Expect("success")


class ValidationError(State):
    name = "validation_error"
    transitions = {"success": "corrected"}

    def detect(self, page):
        return page["screen"] == "validation_error"

    def act(self, page, ctx):
        page["screen"] = "success"
        return Expect("success")


class Success(State):
    name = "success"
    final = True

    def detect(self, page):
        return page["screen"] == "success"


machine = Machine("signup", states=[Form(), ValidationError(), Success()], poll=0)
print(machine.run({"screen": "form"}, ctx={}).state)
print(machine.edges())
```

The form expected `success`. Reality said `validation_error`. The
machine followed reality, recorded the undeclared transition as
dynamic, and finished. That is lenient mode, the default: the model
learns from reality, and you promote the branch to declared later.

- `mode="strict"`: destinations must be permitted, by name in `transitions` or by a `"*"` wildcard transition covering any valid state; outside the expectation and that permission raises `undeclared`. The wildcard is generic permission, `Expect` remains the named intent that breaks ties, and an expected name that is not a state in the machine still fails.
- Lenient forgives a transition between known states. It does not
  invent a state nobody modeled. Grace and a loading state are for
  that.

## The store

`store="transitions.json"` persists observed transitions and unknown
episodes between recreated machines. Diagrams draw what runs
actually observed, dynamic edges dashed. See
[Diagrams and API](diagrams-and-api.md).

Next: [Long-running and async](long-running-and-async.md).
