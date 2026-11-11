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


machine = Machine("login", states=[LoginForm(), LoginError(), Inbox()])
page = {"screen": "login", "email_field": True, "password_field": True, "error": False}
print(machine.run(page, ctx={}, poll=0).state)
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


machine = Machine("send", states=[Compose(), Confirming(), Confirmed()])
page = {"screen": "compose", "messages": 0}
print(machine.run(page, ctx={}, poll=0).state, page["messages"])
```

The baseline in `ctx` is what makes the confirmation about this
send, not about any older message. Full example:
[confirmed_send.py](../examples/confirmed_send.py).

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
