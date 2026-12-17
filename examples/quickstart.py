"""Log in with Playwright, following the screen that actually appears.

The login page is local HTML so the example runs anywhere. Point
``page.goto()`` at a real site and keep the same states: evidence
comes from locators, actions fill and click, and the machine follows
the observed screen when the first password is rejected.

``dashboard=True`` watches the run on a local page and prints the
URL once. The dashboard is a separate install:
``pip install "expect-observe[dashboard]"``.
"""

from typing import Any

from playwright.sync_api import Page, sync_playwright

from expect_observe import Evidence, Expect, Machine, State

LOGIN_PAGE = """
<form id="login">
  <label>Email <input id="email" type="email"></label>
  <label>Password <input id="password" type="password"></label>
  <button id="sign-in" type="submit">Sign in</button>
</form>
<section id="error" hidden>
  <p>Wrong password.</p>
  <button id="retry" type="button">Try again</button>
</section>
<section id="inbox" hidden><h1>Inbox</h1></section>
<script>
  document.querySelector("#login").addEventListener("submit", (event) => {
    event.preventDefault();
    const password = document.querySelector("#password").value;
    if (password === "correct horse") {
      document.querySelector("#login").hidden = true;
      document.querySelector("#inbox").hidden = false;
    } else {
      document.querySelector("#error").hidden = false;
    }
  });
  document.querySelector("#retry").addEventListener("click", () => {
    document.querySelector("#error").hidden = true;
    document.querySelector("#password").value = "";
  });
</script>
"""


class LoginForm(State):
    """The login form is up, with no error banner."""

    name = "login_form"
    label = "Login form"
    checks = ("email field", "password field", "no error banner")
    transitions = {"inbox": "signed in", "login_error": "rejected"}

    def detect(self, page: Page) -> Evidence:
        """Match on named evidence from real locators."""
        return {
            "email field": page.locator("#email").is_visible(),
            "password field": page.locator("#password").is_visible(),
            "no error banner": not page.locator("#error").is_visible(),
        }

    def act(self, page: Page, ctx: dict[str, Any]) -> Expect:
        """Fill, click, and expect the inbox. Expecting is not knowing."""
        page.fill("#email", ctx["email"])
        page.fill("#password", ctx["passwords"].pop(0))
        page.click("#sign-in")
        return Expect("inbox")


class LoginError(State):
    """The site rejected the credentials."""

    name = "login_error"
    label = "Login error"
    transitions = {"login_form": "retry"}

    def detect(self, page: Page) -> bool:
        """Match while the error banner is up."""
        return page.locator("#error").is_visible()

    def act(self, page: Page, ctx: dict[str, Any]) -> Expect:
        """Dismiss the banner and expect the form again."""
        page.click("#retry")
        return Expect("login_form")


class Inbox(State):
    """Signed in. The job is done."""

    name = "inbox"
    final = True

    def detect(self, page: Page) -> bool:
        """Match once the inbox is the observed screen."""
        return page.locator("#inbox").is_visible()


machine = Machine("login", states=[LoginForm(), LoginError(), Inbox()])
print(machine.to_mermaid())
# stateDiagram-v2
#     state "Login form" as login_form
#     note right of login_form: email field
#     note right of login_form: password field
#     note right of login_form: no error banner
#     state "Login error" as login_error
#     login_error --> login_form : retry
#     login_form --> inbox : signed in
#     login_form --> login_error : rejected
#     inbox --> [*]

with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    page = browser.new_page()
    page.set_content(LOGIN_PAGE)
    ctx = {
        "email": "ada@example.com",
        "passwords": ["wrong password", "correct horse"],
    }
    result = machine.run(
        page,
        ctx=ctx,
        poll=0.05,
        sleep=lambda seconds: page.wait_for_timeout(seconds * 1000),
        dashboard=True,
    )
    print(result.state)
    # inbox
    browser.close()
