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
- `run()` returns `Paused(state, need)`. `Finished` means the job
  ended. The result type tells you which happened.
- Supply what is needed, then `resume()` continues the same job on
  the same state instances. Budgets and clocks restart, observation
  rediscovers where the world is.
- `resume()` without a handoff pause raises `ResumeNotAllowed`.

## Witness the paused result

A terminal observer can record or report the handoff. It cannot
resolve or continue the pause:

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
machine.on_terminal(
    lambda result: print("paused:", result.state, "needs", result.need),
    wait=True,
)
paused = machine.run(
    {"screen": "code"},
    ctx={"code": None},
    poll=0,
)
print(paused.state)
```
The machine declares the pause and the need only: channel, wait,
and approval policy belong to the caller. Supply the code, then
call `resume()` as in the first snippet. Full example:
[login_with_code.py](../examples/login_with_code.py).

Next: [When nothing matches](unknown-and-guards.md).
