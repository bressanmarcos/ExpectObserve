# ExpectObserve

[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![CI](https://github.com/bressanmarcos/ExpectObserve/actions/workflows/ci.yml/badge.svg)](https://github.com/bressanmarcos/ExpectObserve/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/expect-observe)](https://pypi.org/project/expect-observe/)
[![Downloads](https://img.shields.io/pypi/dm/expect-observe)](https://pypi.org/project/expect-observe/)

<img src="docs/banner.png" alt="ExpectObserve" width="560">

You act, then observe. A transition is an expectation, and only
evidence confirms it.

Born automating a third-party web page, where a click can land on a
login form, a code prompt, a spinner, or an error. Built for browser
automation with Playwright or Selenium. Nothing in it knows what a
page is, so the same shape works for a robot, a file, or an API.

- Python 3.11+, standard library only at runtime.
- The framework never calls a method on the world.
- Divergence is a named anomaly, never a silent guess.

## Watch a run

The dashboard is not part of the core install. Install it, start
it, then build the machine with `dashboard=True`:

```bash
pip install "expect-observe[dashboard]"
python -m expect_observe_dashboard
```

`pip install expect-observe-dashboard` installs that same package
on its own. Either command is enough. The core stays small, and
the page is only there when you ask for it.

The command serves the page on `http://127.0.0.1:8765`.
`dashboard=True` reports to that URL. A URL such as
`http://127.0.0.1:9000` reports to a dashboard listening there.
A run never starts a dashboard. When none answers there, the run
raises `DashboardUnreachable` and does not start. Several runs can report
to one dashboard. The page
separates them by `run_id`. Leave the argument out, or pass
`False`, and watching stays off: the dashboard package is not
imported.

## First example: log in, follow the screen

You control the clicks. You do not control the next screen. One
state per screen you can recognize, evidence from what is visible,
and every action only expects what comes next:

```python
"""Log in with Playwright, following the screen that actually appears.

The login page is local HTML so the example runs anywhere. Point
``page.goto()`` at a real site and keep the same states: evidence
comes from locators, actions fill and click, and the machine follows
the observed screen when the first password is rejected.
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


with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    page = browser.new_page()
    page.set_content(LOGIN_PAGE)
    machine = Machine(
        "login",
        states=[LoginForm(), LoginError(), Inbox()],
        poll=0.05,
        sleep=lambda seconds: page.wait_for_timeout(seconds * 1000),
    )
    print(machine.to_mermaid())
    # stateDiagram-v2
    #     state "Login form" as login_form
    #     note right of login_form: email field
    #     note right of login_form: password field
    #     note right of login_form: no error banner
    #     state "Login error" as login_error
    #     state "inbox" as inbox
    #     login_error --> login_form : retry
    #     login_form --> inbox : signed in
    #     login_form --> login_error : rejected
    #     inbox --> [*]

    ctx = {
        "email": "ada@example.com",
        "passwords": ["wrong password", "correct horse"],
    }
    result = machine.run(page, ctx=ctx)
    print(result.state)
    # inbox
    browser.close()
```

What to notice:

- This is real Playwright: locators provide the evidence, `fill()`
  and `click()` perform the actions. With Selenium, the same states
  read a `driver` with `find_element()` and act with `send_keys()`
  and `click()`.
- `detect()` returns named evidence. A state is trusted only when
  its evidence matches, and exactly one state may match.
- `Expect("inbox")` is intent, not fact. The first password is
  rejected, the next cycle observes `login_error`, and the machine
  retries instead of assuming the click worked.
- The diagram is not documentation about the code. It is generated
  from the code, checks and labels included.

## Install

```bash
pip install expect-observe
```

That install is the core only. The dashboard is a separate package.
Install it with the extra, or install the package itself:

```bash
pip install "expect-observe[dashboard]"
pip install expect-observe-dashboard
```

Or with uv: `uv add expect-observe`

Distribution: `expect-observe`. Import package: `expect_observe`.
The dashboard distribution is `expect-observe-dashboard`, imported
as `expect_observe_dashboard`.

## Learn

Read in order. Each page teaches one thing, example first:

1. [Your first machine](docs/first-machine.md): states, `detect`,
   `act`, `Expect`, `Stay`, stepping with `step()`.
2. [Evidence and context](docs/evidence-and-context.md): named
   checks, passing data through `ctx`, dependencies through `self`,
   watching each observation
   with `machine.on_observe`, observing every cycle with
   `machine.on_cycle`.
3. [Browser automation](docs/browser-automation.md): the Playwright
   and Selenium shape, confirmed actions, unexpected branches.
4. [Pause for a human](docs/handoff.md): handoff, `Paused`,
   continuing with `run()`, `machine.on_handoff`.
5. [When nothing matches](docs/unknown-and-guards.md): transient
   unknown, anomalies, guards, strict mode, the store.
6. [Long-running and async](docs/long-running-and-async.md): machines
   that rest, and the async twin.
7. [Watch a machine run](docs/dashboard.md): a local page listing
   executions, the graph with the observed state lit, a state
   timeline, and the selected state with its evidence.
8. [Diagrams and API](docs/diagrams-and-api.md): generated diagrams,
   the full surface, honest limits.

## Examples

Complete runnable programs:

- [quickstart.py](examples/quickstart.py): Playwright login, diagram printed.
- [login_with_code.py](examples/login_with_code.py): handoff and continuing the same execution.
- [confirmed_send.py](examples/confirmed_send.py): send once, confirm
  by observation.
- [form_submission.py](examples/form_submission.py): a validation
  branch the happy path did not declare.
- [state_dependencies.py](examples/state_dependencies.py):
  dependencies through `__init__`.
- [long_running_watch.py](examples/long_running_watch.py): resting with `Stay()`.
- [robot_supervisor.py](examples/robot_supervisor.py): a vacuum robot
  supervisory layer.
- [async_login.py](examples/async_login.py): the login flow, async.
- [desk_limits.py](examples/desk_limits.py): overlapping states,
  unknown gaps, and an ambiguous stop.

## Development

The [Makefile](Makefile) wraps the uv commands:

```bash
make sync       # dev environment and the Chromium the tests drive
make check      # lint, typecheck, tests, including every doc example
make format     # apply formatting and lint fixes
make examples   # run every example
make dashboard  # serve the dashboard on http://127.0.0.1:8765
make build      # build both distributions
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT, see [LICENSE](LICENSE). The dashboard vendors
[Cytoscape.js](https://js.cytoscape.org/) 3.35.1 for graph layout,
under its MIT license, included beside the vendored file in
`packages/expect-observe-dashboard/src/expect_observe_dashboard/assets/`.
