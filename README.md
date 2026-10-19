# ExpectObserve

A framework for state-machine programming.

![ExpectObserve: a framework for state-machine programming](docs/social-preview.png)

You act, then observe. A transition is an expectation, and only
evidence confirms it.

Born automating a third-party web page, where a click can land on a
login form, a code prompt, a spinner, or an error. Built for browser
automation with Playwright or Selenium. Nothing in it knows what a
page is, so the same shape works for a robot, a file, or an API.

- Python 3.11+, standard library only at runtime.
- The framework never calls a method on the world.
- Divergence is a named anomaly, never a silent guess.

## Install

```bash
pip install git+https://github.com/bressanmarcos/ExpectObserve.git
```

Or with uv: `uv add git+https://github.com/bressanmarcos/ExpectObserve.git`

Distribution: `expect-observe`. Import package: `expect_observe`.

## Quickstart

Two states. Each confirms itself before the machine trusts it:

```python
"""Minimal ExpectObserve machine: loading, then ready."""

from typing import Any

from expect_observe import Expect, Machine, State


class Loading(State):
    """The spinner is up."""

    name = "loading"
    transitions = {"ready": "spinner gone"}

    def detect(self, page: dict[str, str]) -> bool:
        """Match while the page is loading."""
        return page["screen"] == "loading"

    def act(self, page: dict[str, str], ctx: dict[str, Any]) -> Expect:
        """Finish the load and expect ready."""
        page["screen"] = "ready"
        return Expect("ready")


class Ready(State):
    """The content is there."""

    name = "ready"
    final = True

    def detect(self, page: dict[str, str]) -> bool:
        """Match once the page is ready."""
        return page["screen"] == "ready"


machine = Machine("demo", states=[Loading(), Ready()])
print(machine.run({"screen": "loading"}, ctx={}, poll=0).state)
```

It prints `ready`. What happened:

1. Every state ran `detect(page)`. Only `Loading` matched, so
   `loading` was the **observed state**.
2. `Loading.act()` did the work and returned `Expect("ready")`, the
   **expected state**. Intent, not fact.
3. The next cycle observed again. `Ready` matched, `final = True`
   ended the job with `Finished(state="ready")`.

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

- [quickstart.py](examples/quickstart.py): loading, then ready.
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
