"""Form submission with a declared validation-error branch.

The form state declares both outcomes of a submit: ``success`` and
``validation_error``. The first submit carries a placeholder invalid
email, detection confirms the error branch, the error state corrects
the data in the context, and the second submit confirms ``success``.
"""

from __future__ import annotations

from typing import Any

from expect_observe import Evidence, Expect, Machine, State


def main() -> None:
    """Submit, correct the validation error, and print the outcome."""
    machine = build_machine()
    page = FakePage()
    ctx: dict[str, Any] = {"name": "Example User", "email": "not-an-email"}

    print(machine.run(page, ctx).state)
    print(page.submitted)
    print(machine.to_mermaid())


def build_machine() -> Machine:
    """Build the form machine: form, validation error, success."""
    return Machine("signup_form", states=[Form(), ValidationError(), Success()], poll=0)


class Form(State):
    """The signup form is on screen."""

    name = "form"
    label = "Form"
    checks = ("name field visible", "email field visible")
    transitions = {
        "success": "valid submit",
        "validation_error": "invalid submit",
    }

    def detect(self, page: FakePage) -> Evidence:
        """Match while both form fields show."""
        return {
            "name field visible": page.screen == "form",
            "email field visible": page.screen == "form",
        }

    def act(self, page: FakePage, ctx: dict[str, Any]) -> Expect:
        """Submit the context data and expect success."""
        page.submit(ctx["name"], ctx["email"])
        return Expect("success")


class ValidationError(State):
    """The server rejected the submit and shows the error banner."""

    name = "validation_error"
    label = "Validation error"
    checks = ("error banner visible",)
    transitions = {"success": "corrected submit"}

    def detect(self, page: FakePage) -> Evidence:
        """Match while the error banner shows."""
        return {"error banner visible": page.screen == "error"}

    def act(self, page: FakePage, ctx: dict[str, Any]) -> Expect:
        """Correct the email and submit again, expecting success."""
        ctx["email"] = "user@example.com"
        page.submit(ctx["name"], ctx["email"])
        return Expect("success")


class Success(State):
    """The confirmation is on screen and the form is gone."""

    name = "success"
    label = "Success"
    checks = ("confirmation visible", "form hidden")
    final = True

    def detect(self, page: FakePage) -> Evidence:
        """Match once the confirmation shows and the form does not."""
        return {
            "confirmation visible": page.screen == "success",
            "form hidden": page.screen != "form",
        }


class FakePage:
    """Stand-in for a signup form page with server-side validation."""

    def __init__(self) -> None:
        """Start on the form screen with nothing submitted."""
        self.screen = "form"
        self.submitted: dict[str, str] = {}

    def submit(self, name: str, email: str) -> None:
        """Accept a plausible email, reject anything else with an error."""
        if "@" in email:
            self.submitted = {"name": name, "email": email}
            self.screen = "success"
        else:
            self.screen = "error"


if __name__ == "__main__":
    main()
