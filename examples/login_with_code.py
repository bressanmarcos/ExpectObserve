"""Login flow with a human handoff for the one-time code.

The code screen is two states. ``awaiting_code`` carries
``handoff=True`` and matches while the context holds no code, so
observing it pauses the execution and ``run()`` returns ``Paused``.
``entering_code`` matches the same screen once the code is there and
types it. The machine knows no channel and no human time: the caller
collects the code however it likes, puts it in the context, and calls
``run()`` again on the same machine, or passes an ``on_handoff``
callback to resolve the pause inside the call. All values here are
placeholders.
"""

from __future__ import annotations

from typing import Any

from expect_observe import Evidence, Expect, Machine, State


def main() -> None:
    """Run until the code prompt, supply a code, and run on to the inbox."""
    machine = build_machine()
    page = FakePage()
    ctx: dict[str, Any] = {
        "username": "user@example.com",
        "password": "placeholder-password",
        "code": None,
    }

    paused = machine.run(page, ctx)
    print(paused)

    # A human reads the code from their mailbox or authenticator app.
    # The handoff was a pause, so the same machine continues the job.
    ctx["code"] = "000000"
    print(machine.run(page, ctx).state)


def build_machine() -> Machine:
    """Build the login machine: form, code prompt, inbox."""
    return Machine(
        "login",
        states=[LoginForm(), AwaitingCode(), EnteringCode(), Inbox()],
        poll=0,
    )


class LoginForm(State):
    """The username and password fields are on screen."""

    name = "login_form"
    label = "Login form"
    checks = ("username field visible", "password field visible")
    transitions = {
        "awaiting_code": "credentials accepted",
        "entering_code": "credentials accepted",
    }

    def detect(self, page: FakePage) -> Evidence:
        """Match while both credential fields show."""
        return {
            "username field visible": page.screen == "login",
            "password field visible": page.screen == "login",
        }

    def act(self, page: FakePage, ctx: dict[str, Any]) -> Expect:
        """Submit the credentials and expect the code prompt."""
        page.submit_credentials(ctx["username"], ctx["password"])
        return Expect("awaiting_code", "entering_code")


class AwaitingCode(State):
    """The code field is on screen and no code was supplied yet."""

    name = "awaiting_code"
    label = "Awaiting one-time code"
    checks = ("code field visible", "no code supplied")
    transitions = {"entering_code": "code supplied"}
    handoff = True

    def detect(self, page: FakePage, ctx: dict[str, Any]) -> Evidence:
        """Match while the code field shows and the context has no code."""
        return {
            "code field visible": page.screen == "code",
            "no code supplied": not ctx["code"],
        }


class EnteringCode(State):
    """The code field is on screen and the code is at hand."""

    name = "entering_code"
    label = "Entering code"
    checks = ("code field visible", "code supplied")
    transitions = {"inbox": "code accepted"}

    def detect(self, page: FakePage, ctx: dict[str, Any]) -> Evidence:
        """Match while the code field shows and the context has the code."""
        return {
            "code field visible": page.screen == "code",
            "code supplied": bool(ctx["code"]),
        }

    def act(self, page: FakePage, ctx: dict[str, Any]) -> Expect:
        """Submit the code and expect the inbox."""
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
