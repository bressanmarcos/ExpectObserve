# ExpectObserve

[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
<!-- Enable when the repository is public and the package is on PyPI:
[![CI](https://github.com/bressanmarcos/ExpectObserve/actions/workflows/ci.yml/badge.svg)](https://github.com/bressanmarcos/ExpectObserve/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/expect-observe)](https://pypi.org/project/expect-observe/)
[![Downloads](https://img.shields.io/pypi/dm/expect-observe)](https://pypi.org/project/expect-observe/)
-->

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

## First example: log in, follow the screen

You control the clicks. You do not control the next screen. One
state per screen you can recognize, evidence from what is visible,
and every action only expects what comes next:

```python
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
```

It prints the diagram generated from the same definition, then the
final observed state:

```mermaid
stateDiagram-v2
    state "Login form" as login_form
    note right of login_form: email field
    note right of login_form: password field
    note right of login_form: no error banner
    state "Login error" as login_error
    login_error --> login_form : retry
    login_form --> inbox : signed in
    login_form --> login_error : rejected
    inbox --> [*]
```

```text
inbox
```

What to notice:

- `detect()` returns named evidence. A state is trusted only when
  its evidence matches, and exactly one state may match.
- `Expect("inbox")` is intent, not fact. The next cycle observes
  again, and `login_error` is already declared for the branch where
  the site says no.
- The diagram is not documentation about the code. It is generated
  from the code, checks and labels included.
- Replace the dict with a Playwright `page` or a Selenium `driver`.
  The machine does not change.

## Install

```bash
pip install git+https://github.com/bressanmarcos/ExpectObserve.git
```

Or with uv: `uv add git+https://github.com/bressanmarcos/ExpectObserve.git`

Distribution: `expect-observe`. Import package: `expect_observe`.

## Learn

Read in order. Each page teaches one thing, example first:

1. [Your first machine](docs/first-machine.md): states, `detect`,
   `act`, `Expect`, `Stay`, `Done`.
2. [Evidence and context](docs/evidence-and-context.md): named
   checks, passing data through `ctx`, dependencies through `self`.
3. [Browser automation](docs/browser-automation.md): the Playwright
   and Selenium shape, confirmed actions, unexpected branches.
4. [Pause for a human](docs/handoff.md): handoff, `Paused`,
   `resume()`, `on_handoff`.
5. [When nothing matches](docs/unknown-and-guards.md): transient
   unknown, anomalies, guards, strict mode, the store.
6. [Perpetual and async](docs/perpetual-and-async.md): machines
   that rest, and the async twin.
7. [Diagrams and API](docs/diagrams-and-api.md): generated diagrams,
   the full surface, honest limits.

## Examples

Complete runnable programs with fake worlds:

- [quickstart.py](examples/quickstart.py): browser login, diagram printed.
- [login_with_code.py](examples/login_with_code.py): handoff and resume.
- [confirmed_send.py](examples/confirmed_send.py): send once, confirm
  by observation.
- [form_submission.py](examples/form_submission.py): a validation
  branch the happy path did not declare.
- [state_dependencies.py](examples/state_dependencies.py):
  dependencies through `__init__`.
- [perpetual_watch.py](examples/perpetual_watch.py): resting with `Stay()`.
- [robot_supervisor.py](examples/robot_supervisor.py): a vacuum robot
  supervisory layer.
- [async_login.py](examples/async_login.py): the login flow, async.

## Development

```bash
uv sync
make check     # lint, typecheck, tests, including every doc example
make examples  # run every example
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT, see [LICENSE](LICENSE).
