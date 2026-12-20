# Pause for a human

Some screens need a person: a one-time code, an approval, a captcha
you solve yourself. Declare the pause. The caller owns the channel.

```python
from expect_observe import Done, Expect, Machine, State


class CodePrompt(State):
    name = "code_prompt"
    transitions = {"inbox": "code accepted"}
    handoff = True
    need = "one-time code"

    def detect(self, page):
        return page["screen"] == "code"

    def act(self, page, ctx):
        if not ctx["code"]:
            return Done()
        page["screen"] = "inbox"
        return Expect("inbox")


class Inbox(State):
    name = "inbox"
    final = True

    def detect(self, page):
        return page["screen"] == "inbox"


machine = Machine("login", states=[CodePrompt(), Inbox()])
page = {"screen": "code"}
ctx = {"code": None}
paused = machine.run(page, ctx, poll=0)
print(paused.state, paused.need)
ctx["code"] = "000000"
print(machine.resume(page, ctx, poll=0).state)
```

- `handoff = True` plus a declared `need`: `Done()` here pauses
  instead of ending.
- `run()` returns `Paused(state, need)`. `Finished` means the execution
  ended. The result type tells you which happened.
- Supply what is needed, then `resume()` continues the same execution on
  the same state instances. Budgets and clocks restart, observation
  rediscovers where the world is.
- `resume()` without a handoff pause raises `ResumeNotAllowed`.

## Resolve inside the call

When the caller can answer right away, an `on_handoff` subscriber
resolves the pause without returning:

```python
from expect_observe import Done, Expect, Machine, State


class CodePrompt(State):
    name = "code_prompt"
    transitions = {"inbox": "code accepted"}
    handoff = True
    need = "one-time code"

    def detect(self, page):
        return page["screen"] == "code"

    def act(self, page, ctx):
        if not ctx["code"]:
            return Done()
        page["screen"] = "inbox"
        return Expect("inbox")


class Inbox(State):
    name = "inbox"
    final = True

    def detect(self, page):
        return page["screen"] == "inbox"


ctx = {"code": None}


def collect_code(paused):
    print("paused:", paused.state, "needs", paused.need)
    ctx["code"] = "000000"
    return True


machine = Machine("login", states=[CodePrompt(), Inbox()])
machine.on_handoff(collect_code)
result = machine.run({"screen": "code"}, ctx, poll=0)
print(result.state)
```

Return `True` to continue, `False` to stay paused. With several
subscribers, any one returning `True` continues. The machine
declares the pause and the need only: channel, wait, and approval
policy belong to the caller. Full example:
[login_with_code.py](../examples/login_with_code.py).

Next: [When nothing matches](unknown-and-guards.md).
