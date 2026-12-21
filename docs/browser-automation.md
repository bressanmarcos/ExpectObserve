# Browser automation

This is where ExpectObserve was born. With Playwright or Selenium you
control the clicks. You do not control what the next screen is.

The shape is always the same: one state per screen you can recognize,
evidence from what is visible, actions that expect the next screen.

```python
from expect_observe import Expect, Machine, State


class LoginForm(State):
    name = "login_form"
    checks = ("email field", "password field", "no error banner")
    transitions = {"inbox": "signed in", "login_error": "rejected"}

    def detect(self, page):
        return {
            "email field": page["email_field"],
            "password field": page["password_field"],
            "no error banner": not page["error"],
        }

    def act(self, page, ctx):
        # With Playwright: page.fill("#email", ctx["email"]) and click.
        # With Selenium: driver.find_element(...).send_keys(...) and click.
        page["screen"] = "inbox"
        return Expect("inbox")


class LoginError(State):
    name = "login_error"
    transitions = {"login_form": "retry"}

    def detect(self, page):
        return page["error"]

    def act(self, page, ctx):
        page["error"] = False
        return Expect("login_form")


class Inbox(State):
    name = "inbox"
    final = True

    def detect(self, page):
        return page["screen"] == "inbox"


machine = Machine("login", states=[LoginForm(), LoginError(), Inbox()], poll=0)
page = {"screen": "login", "email_field": True, "password_field": True, "error": False}
print(machine.run(page, ctx={}).state)
```

Replace the dict reads with locators and the dict writes with clicks.
The machine does not change. It never calls a method on the page:
your states do.

## Confirm irreversible actions

Sending is irreversible. Send once, then let detection confirm:

```python
from expect_observe import Expect, Machine, State, Stay


class Compose(State):
    name = "compose"
    transitions = {"confirming": "sent"}

    def detect(self, page):
        return page["screen"] == "compose"

    def act(self, page, ctx):
        ctx["baseline"] = page["messages"]
        page["messages"] += 1
        page["screen"] = "confirming"
        return Expect("confirming")


class Confirming(State):
    name = "confirming"
    transitions = {"confirmed": "message appeared"}

    def detect(self, page):
        return page["screen"] == "confirming"

    def act(self, page, ctx):
        # Never send again here. Only wait for proof.
        page["screen"] = "confirmed"
        return Stay()


class Confirmed(State):
    name = "confirmed"
    final = True

    def detect(self, page, ctx=None):
        ctx = ctx or {}
        return "baseline" in ctx and page["messages"] > ctx["baseline"]


machine = Machine("send", states=[Compose(), Confirming(), Confirmed()], poll=0)
page = {"screen": "compose", "messages": 0}
print(machine.run(page, ctx={}).state, page["messages"])
```

The baseline in `ctx` is what makes the confirmation about this
send, not about any older message. Full example:
[confirmed_send.py](../examples/confirmed_send.py).

## Reobserve before you act

A popup can open between observing a screen and acting on it. By
default the machine runs the current state's `detect()` again right
before its `act()`. When the state no longer matches, the action is
aborted, no act budget is consumed, and the cycle restarts at once
observing the new reality, popup included, as its own state if you
model one.

That is why `detect()` must be cheap and pure by design: it already
runs every cycle, and now it runs twice in the cycle that acts. No
side effects, no network round trip, just evidence read from the
world. Turn reobservation off only when a detector breaks that
contract, costs real network time, or the world changes so fast
that aborted actions loop:

```python
from expect_observe import Expect, Machine, State


class ExpensiveCheck(State):
    name = "expensive"
    transitions = {"done": ""}
    # This detector costs a network round trip: do not run it twice.
    reobserve_before_act = False

    def detect(self, page):
        return page["screen"] == "expensive"

    def act(self, page, ctx):
        page["screen"] = "done"
        return Expect("done")


class Done(State):
    name = "done"
    final = True

    def detect(self, page):
        return page["screen"] == "done"


machine = Machine("demo", states=[ExpensiveCheck(), Done()], poll=0)
print(machine.run({"screen": "expensive"}, ctx={}).state)
```

The same flag on the machine, `Machine(..., reobserve_before_act=False)`,
turns it off everywhere. A state setting wins over the machine: a
state with `reobserve_before_act = True` reobserves even when the
machine turned it off, and `None`, the default, inherits.

## A modal over any page

A cookie banner, language picker, or login wall can open over any
screen, and the screen underneath still matches its detector. Give
the modal higher `priority`: when several states match at once,
the highest priority wins before history and expectation, so the
modal is the observed state and the page below needs no check
excluding it.

```python
from expect_observe import Expect, Machine, State


class Page(State):
    name = "page"
    transitions = {"done": "finished"}

    def detect(self, page):
        return page["screen"] == "page"

    def act(self, page, ctx):
        page["screen"] = "done"
        return Expect("done")


class CookieBanner(State):
    name = "cookie_banner"
    priority = 10

    def detect(self, page):
        return page["banner"]

    def act(self, page, ctx):
        # Playwright: page.locator("#cookie-accept").click()
        # Selenium: driver.find_element(By.ID, "cookie-accept").click()
        page["banner"] = False
        return None


class Done(State):
    name = "done"
    final = True

    def detect(self, page):
        return page["screen"] == "done"


machine = Machine(
    "shop", states=[Page(), CookieBanner(), Done()], mode="strict", poll=0
)
page = {"screen": "page", "banner": True}
print(machine.run(page, ctx={}).state)
```

Closing the modal returns `None`: the action was self-contained,
nothing is expected, and the next cycle observes whatever reality
is underneath with no bias.

Only the ordering matters. No value is special, negative values
are allowed, and shifting every priority by the same amount
changes nothing: `priority = 1` over the default `0` is the same
effect as `10` over `0`, and a background state that should lose
to every default state matching beside it takes a negative value.
In strict mode, crossing priority needs no declared edge, because
a higher-priority state can interrupt any lower-priority state and
return to any of them, while moving between states of equal
priority keeps the declared-edge contract. Diagrams draw states
above the lowest priority present as dashed side nodes instead of
an edge to every state. Use distinct priorities only where
precedence should differ: giving an ordinary state its own
priority also dispenses with its edges across priority.

## Click the element, not the coordinates

Reobservation shrinks the race. Programmatic clicks remove most of
what is left:

- Playwright: `page.locator("#submit").click()` resolves the
  element, waits for it to be actionable, and clicks that element.
- Selenium: `driver.find_element(By.ID, "submit").click()` clicks
  the element you found.
- Avoid mouse clicks by coordinate, `page.mouse.click(x, y)` and
  Selenium action chains aimed at offsets. Coordinates are a guess
  about layout at click time: a popup, banner, or late-loading
  element can land under that point between detecting and
  clicking, and the click goes to whatever is on top. An element
  click goes to the element you named, or fails loudly when
  something covers it, and a loud failure is evidence the next
  observation can use.

## Branches you did not expect

A submit can land on a validation error. Declare both outcomes, and
the error state corrects the data and goes back:

[form_submission.py](../examples/form_submission.py) is the complete
program. When reality takes a branch nobody declared, lenient mode
records it as a dynamic transition instead of failing. See
[When nothing matches](unknown-and-guards.md).

## Waits become states

A spinner is a state, not a sleep:

- Model `loading` with the app global loading signal as evidence.
- Transitions from `loading` to every screen, and back.
- Keep the evidence narrow. A state that matches everything
  destroys the uniqueness guard.

The instant between screens, when nothing matches yet, is covered in
[When nothing matches](unknown-and-guards.md).

Next: [Pause for a human](handoff.md).
