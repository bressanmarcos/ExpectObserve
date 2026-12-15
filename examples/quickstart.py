"""Log in through a browser page, following the observed screen.

The page is a dict so the example runs anywhere. In a real job the
dict reads become Playwright locators or Selenium find_element calls,
and the dict writes become fill, send_keys, and click. The machine
does not change.
"""

from typing import Any

from expect_observe import Evidence, Expect, Machine, State


class LoginForm(State):
    """The login form is up, with no error banner."""

    name = "login_form"
    label = "Login form"
    checks = ("email field", "password field", "no error banner")
    transitions = {"inbox": "signed in", "login_error": "rejected"}

    def detect(self, page: dict[str, Any]) -> Evidence:
        """Match on named evidence, not on a URL guess."""
        return {
            "email field": page["screen"] == "login",
            "password field": page["screen"] == "login",
            "no error banner": not page["error"],
        }

    def act(self, page: dict[str, Any], ctx: dict[str, Any]) -> Expect:
        """Fill, click, and expect the inbox. Expecting is not knowing."""
        # Playwright: page.fill("#email", ctx["email"]); page.click("#sign-in")
        # Selenium: driver.find_element(...).send_keys(...); submit.click()
        page["screen"] = "inbox"
        return Expect("inbox")


class LoginError(State):
    """The site rejected the credentials."""

    name = "login_error"
    label = "Login error"
    transitions = {"login_form": "retry"}

    def detect(self, page: dict[str, Any]) -> bool:
        """Match while the error banner is up."""
        return page["error"]

    def act(self, page: dict[str, Any], ctx: dict[str, Any]) -> Expect:
        """Clear the banner and go back to the form."""
        page["error"] = False
        page["screen"] = "login"
        return Expect("login_form")


class Inbox(State):
    """Signed in. The job is done."""

    name = "inbox"
    final = True

    def detect(self, page: dict[str, Any]) -> bool:
        """Match once the inbox is the observed screen."""
        return page["screen"] == "inbox"


machine = Machine("login", states=[LoginForm(), LoginError(), Inbox()])
print(machine.to_mermaid())
page = {"screen": "login", "error": False}
print(machine.run(page, ctx={}, poll=0).state)
