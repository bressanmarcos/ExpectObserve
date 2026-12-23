"""Async login flow: same definition, coroutine detectors and actions.

The async twin of the login example, for worlds whose API is async.
The ``awaiting_code`` handoff is resolved inside the run by an async
``on_handoff`` callback: the machine declares the pause, the caller
decides the channel and the wait, and the next observation finds
``entering_code``. All values here are
placeholders.
"""

from __future__ import annotations

import asyncio
from typing import Any

from expect_observe import AsyncMachine, AsyncState, Expect, Paused


async def main() -> None:
    """Run the async login machine to the inbox."""
    machine = build_machine()
    page = FakeAsyncPage()
    ctx: dict[str, Any] = {"code": None}

    async def collect_code(paused: Paused) -> bool:
        """Stand in for asking the human through any channel."""
        print("paused:", paused.state)
        ctx["code"] = "000000"
        return True

    machine.on_handoff(collect_code)
    result = await machine.run(page, ctx)
    print(result.state)


def build_machine() -> AsyncMachine:
    """Build the async login machine: form, code prompt, inbox."""
    return AsyncMachine(
        "async-login",
        states=[LoginForm(), AwaitingCode(), EnteringCode(), Inbox()],
        poll=0,
    )


class LoginForm(AsyncState):
    """The username and password fields are on screen."""

    name = "login_form"
    transitions = {
        "awaiting_code": "credentials accepted",
        "entering_code": "credentials accepted",
    }

    async def detect(self, page: FakeAsyncPage) -> bool:
        """Match while the login screen shows."""
        return page.screen == "login"

    async def act(self, page: FakeAsyncPage, ctx: dict[str, Any]) -> Expect:
        """Submit the credentials and expect the code prompt."""
        await page.submit_credentials()
        return Expect("awaiting_code", "entering_code")


class AwaitingCode(AsyncState):
    """The code field is on screen and no code was supplied yet."""

    name = "awaiting_code"
    transitions = {"entering_code": "code supplied"}
    handoff = True

    async def detect(self, page: FakeAsyncPage, ctx: dict[str, Any]) -> bool:
        """Match while the code field shows and the context has no code."""
        return page.screen == "code" and not ctx["code"]


class EnteringCode(AsyncState):
    """The code field is on screen and the code is at hand."""

    name = "entering_code"
    transitions = {"inbox": "code accepted"}

    async def detect(self, page: FakeAsyncPage, ctx: dict[str, Any]) -> bool:
        """Match while the code field shows and the context has the code."""
        return page.screen == "code" and bool(ctx["code"])

    async def act(self, page: FakeAsyncPage, ctx: dict[str, Any]) -> Expect:
        """Submit the code and expect the inbox."""
        await page.submit_code(ctx["code"])
        return Expect("inbox")


class Inbox(AsyncState):
    """The inbox is on screen: the login is confirmed."""

    name = "inbox"
    final = True

    async def detect(self, page: FakeAsyncPage) -> bool:
        """Match once the inbox shows."""
        return page.screen == "inbox"


class FakeAsyncPage:
    """Stand-in for an async browser page with two screens."""

    def __init__(self) -> None:
        """Start on the login screen."""
        self.screen = "login"

    async def submit_credentials(self) -> None:
        """Accept the placeholder credentials and show the code prompt."""
        self.screen = "code"

    async def submit_code(self, code: str) -> None:
        """Accept the placeholder code and show the inbox."""
        if code == "000000":
            self.screen = "inbox"


if __name__ == "__main__":
    asyncio.run(main())
