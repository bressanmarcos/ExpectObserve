"""Send a message once, then let detection confirm the result.

Sending is irreversible, so the machine records a baseline message
count in the context before acting and never sends again while the
confirmation is pending. The ``sent_and_confirmed`` detector is a
Mealy detector, ``detect(page, ctx)``: the page alone cannot prove
that this send landed, the count relative to the baseline can.
"""

from __future__ import annotations

from typing import Any

from expect_observe import Evidence, Expect, Machine, State, Stay


def main() -> None:
    """Send one placeholder message and print the confirmed outcome."""
    page = FakePage()
    machine = build_machine(page)
    ctx: dict[str, Any] = {"text": "placeholder message", "sent": False}

    print(machine.run(page, ctx).state)
    print(page.messages)
    print("send calls:", page.send_calls)
    assert page.send_calls == 1


def build_machine(page: FakePage) -> Machine:
    """Build the send machine: compose, awaiting confirmation, confirmed.

    Each poll advances the fake page, standing in for real time passing.
    """
    return Machine(
        "send_message",
        states=[Compose(), AwaitingConfirmation(), SentAndConfirmed()],
        poll=0,
        sleep=lambda _: page.advance(),
    )


class Compose(State):
    """The composer is open and nothing was sent yet."""

    name = "compose"
    label = "Compose"
    transitions = {"awaiting_confirmation": "message sent"}

    def detect(self, page: FakePage, ctx: dict[str, Any] | None = None) -> bool:
        """Match while the composer shows and no send happened."""
        return page.composer_visible() and not (ctx and ctx["sent"])

    def act(self, page: FakePage, ctx: dict[str, Any]) -> Expect:
        """Record the baseline, send once, expect confirmation."""
        ctx["baseline"] = len(page.messages)
        page.send_message(ctx["text"])
        ctx["sent"] = True
        return Expect("awaiting_confirmation")


class AwaitingConfirmation(State):
    """The message was sent and its confirmation is still pending."""

    name = "awaiting_confirmation"
    label = "Awaiting confirmation"
    transitions = {"sent_and_confirmed": "confirmation shown"}

    def detect(self, page: FakePage, ctx: dict[str, Any] | None = None) -> bool:
        """Match after the send, before the confirmation shows."""
        return bool(ctx and ctx["sent"]) and not page.confirmation_visible()

    def act(self, page: FakePage, ctx: dict[str, Any]) -> Stay:
        """Wait for evidence. The send already happened, never resend."""
        return Stay()


class SentAndConfirmed(State):
    """The message count grew past the baseline and confirmation shows."""

    name = "sent_and_confirmed"
    label = "Sent and confirmed"
    checks = ("message count increased", "confirmation visible")
    final = True

    def detect(self, page: FakePage, ctx: dict[str, Any] | None = None) -> Evidence:
        """Match when the count beat the baseline and confirmation shows."""
        baseline = (
            ctx.get("baseline", len(page.messages)) if ctx else len(page.messages)
        )
        return {
            "message count increased": len(page.messages) > baseline,
            "confirmation visible": page.confirmation_visible(),
        }


class FakePage:
    """Stand-in for a message page whose confirmation arrives after a wait."""

    def __init__(self) -> None:
        """Start with one earlier message and no pending confirmation."""
        self.messages = ["earlier message"]
        self.send_calls = 0
        self._pending_waits = 0
        self._confirmed = False

    def composer_visible(self) -> bool:
        """Report whether the message composer is on screen."""
        return True

    def confirmation_visible(self) -> bool:
        """Report whether the delivery confirmation is on screen."""
        return self._confirmed

    def send_message(self, text: str) -> None:
        """Append the message and schedule its confirmation."""
        self.send_calls += 1
        self.messages.append(text)
        self._pending_waits = 2

    def advance(self) -> None:
        """Let one pause pass: the confirmation lands after two."""
        if self._pending_waits > 0:
            self._pending_waits -= 1
            if self._pending_waits == 0:
                self._confirmed = True


if __name__ == "__main__":
    main()
