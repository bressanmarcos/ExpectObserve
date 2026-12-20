"""Login flow with a human handoff for the one-time code.

The ``awaiting_code`` state carries ``handoff=True`` and its ``act()``
returns ``Done()`` while no code is available, so ``run()`` returns
``Paused`` declaring the state and its need. The machine knows no
channel and no human time: the caller collects the code however it
likes, puts it in the context, and calls ``run()`` again on the same
machine, or passes an ``on_handoff`` callback to resolve the pause
inside the call. All values here are placeholders.
"""

from __future__ import annotations

from typing import Any

from expect_observe import Done, Evidence, Expect, Machine, State


def main() -> None:
    """Run until the code prompt, supply a code, and run on to the inbox."""
    machine = build_machine()
    page = FakePage()
    ctx: dict[str, Any] = {
        "username": "user@example.com",
        "password": "placeholder-password",
        "code": None,
    }

    paused = machine.run(page, ctx, poll=0)
    print(paused)

    # A human reads the code from their mailbox or authenticator app.
    # The handoff was a pause, so the same machine continues the job.
    ctx["code"] = "000000"
    print(machine.run(page, ctx, poll=0).state)


def build_machine() -> Machine:
    """Build the login machine: form, code prompt, inbox."""
    return Machine("login", states=[LoginForm(), AwaitingCode(), Inbox()])


class LoginForm(State):
    """The username and password fields are on screen."""

    name = "login_form"
    label = "Login form"
    checks = ("username field visible", "password field visible")
    transitions = {"awaiting_code": "credentials accepted"}

    def detect(self, page: FakePage) -> Evidence:
        """Match while both credential fields show."""
        return {
            "username field visible": page.screen == "login",
            "password field visible": page.screen == "login",
        }

    def act(self, page: FakePage, ctx: dict[str, Any]) -> Expect:
        """Submit the credentials and expect the code prompt."""
        page.submit_credentials(ctx["username"], ctx["password"])
        return Expect("awaiting_code")


class AwaitingCode(State):
    """The code field is on screen, waiting on a human."""

    name = "awaiting_code"
    label = "Awaiting code"
    checks = ("code field visible",)
    transitions = {"inbox": "code accepted"}
    handoff = True
    need = "one-time code"

    def detect(self, page: FakePage) -> Evidence:
        """Match while the code field shows."""
        return {"code field visible": page.screen == "code"}

    def act(self, page: FakePage, ctx: dict[str, Any]) -> Done | Expect:
        """Hand off while no code is available, else submit it."""
        if not ctx["code"]:
            return Done()
        page.submit_code(ctx["code"])
        return Expect("inbox")


class Inbox(State):
    """The inbox is on screen: the login is confirmed."""

    name = "inbox"
    label = "Inbox"
    final = True

    def detect(self, page: FakePage) -> bool:
        """Match once the inbox shows."""
        return page.screen == "inbox"


class FakePage:
    """Stand-in for a browser page with a login and code screen."""

    def __init__(self) -> None:
        """Start on the login screen."""
        self.screen = "login"

    def submit_credentials(self, username: str, password: str) -> None:
        """Accept any placeholder credentials and show the code prompt."""
        if username and password:
            self.screen = "code"

    def submit_code(self, code: str) -> None:
        """Accept the placeholder code and show the inbox."""
        if code == "000000":
            self.screen = "inbox"


if __name__ == "__main__":
    main()
