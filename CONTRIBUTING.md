# Contributing

Thanks for helping improve ExpectObserve. This guide covers setup, the
conventions the codebase follows, and examples of the two most common
changes: adding a state pattern to the tests and extending the
framework itself.

## Setup

You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/bressanmarcos/ExpectObserve.git ExpectObserve
cd ExpectObserve
make sync
make test
```

The [Makefile](Makefile) wraps every uv command this guide uses.
`make sync` runs `uv sync`, which creates the virtual environment
and installs the dev group, pytest, ruff, ty, and Playwright, then
installs the Chromium the browser tests drive. The repository is a uv workspace with two
distributions, each in its own folder with its own
`pyproject.toml` and `src/`: the core in `packages/expect-observe`
and the dashboard in `packages/expect-observe-dashboard`. The root
`pyproject.toml` is the workspace only: the dev group and the
ruff and pytest settings. `README.md` and `LICENSE` live only at the
root. Both packages read the root README through the metadata hook
in each package's `hatch_build.py`, two identical files, and each
sdist copies both files in at build time.
Both install editable, so tests import the dashboard from its own
package. The framework itself has no runtime dependencies, and it
should stay that way; the dashboard depends on the core, never the
other way, and the core `dashboard` extra depends on the dashboard
distribution so `pip install "expect-observe[dashboard]"` brings
both while the base install stays small.

## Checks

`make check` runs all of them, and all must pass before a change
is ready:

```bash
make check      # lint, typecheck, test, in that order
make lint       # uv run ruff check . and ruff format --check .
make typecheck  # uv run ty check
make test       # uv run pytest
make format     # apply formatting and lint fixes
make examples   # run every example program
make dashboard  # serve the dashboard to watch a local run
```

Call the uv command directly to pass arguments, for example
`uv run pytest tests/test_handoff.py -k pause`.

CI runs the same commands on Python 3.11, 3.12, and 3.13 for every push and
pull request.

## Conventions

- **Commits:** Conventional Commits, small and coherent, for example
  `feat: annotate dynamic edges with last seen date` or
  `fix: keep evidence when a detector raises`. Breaking changes use
  the `!` marker, for example `refactor!: rename Machine.run poll`.
- **Order:** stepdown rule in every file. Public API and main flow at
  the top, helpers below in call order. In classes, public methods
  come before private ones.
- **Docstrings and typing:** Google style docstrings on public
  modules, classes, and methods, and typed public APIs.
- **World and context:** `world` and `ctx` belong to the user. The
  library never reads, writes, inspects, copies, or serializes them;
  it only hands them to `detect()`, `act()`, and the user's own
  callbacks.
- **Language:** code, docs, and commit messages in English.
- **Fixtures:** placeholders only. No real credentials, profiles,
  screenshots, or personal identifiers, in code or in tests.

## Example: a test with a fake page

Core tests never open a browser. A fake world carries just the surface the
detectors read: the framework calls no method on it, and pausing is
the machine's injectable `sleep` callback, `time.sleep` by default.
The dashboard page is the exception: those tests open Chromium with
Playwright, already a dev dependency, and assert what the page shows.

```python
from expect_observe import Expect, Machine, State


class FakePage:
    def __init__(self, screen: str) -> None:
        self.screen = screen


class Loading(State):
    name = "loading"
    transitions = {"ready": ""}

    def detect(self, page):
        return page.screen == "loading"

    def act(self, page, ctx):
        page.screen = "ready"
        return Expect("ready")


class Ready(State):
    name = "ready"
    final = True

    def detect(self, page):
        return page.screen == "ready"


def build_machine() -> Machine:
    return Machine("demo", states=[Loading(), Ready()], poll=0)


def test_loading_reaches_ready() -> None:
    machine = build_machine()
    assert machine.run(FakePage("loading"), ctx=None) == "ready"
    assert ("loading", "ready") in machine.observed
```

State classes sit at module level and a thin builder assembles the
machine, in tests as in user code. A machine carries one execution, so
a test that needs another execution calls the builder again. A handoff
pause is the one continuation: ``run()`` again picks the same execution up
on the same instances. New behavior needs
a test in this style: arrange the fake page, run the machine or
call `observe()` directly, and assert the
observed state, the recorded transitions, or the `Anomaly` kind.

## Example: named evidence in a detector

When a state needs several conditions, return a mapping of check
label to boolean and declare the same labels in `checks`. The state
matches only when every check is true, and the labels show up in
diagrams:

```python
class Ready(State):
    name = "ready"
    label = "Ready"
    checks = ("spinner hidden", "content visible")
    final = True

    def detect(self, page) -> dict[str, bool]:
        return {
            "spinner hidden": not page.spinner_visible(),
            "content visible": page.content_visible(),
        }
```

## Example: extending the framework

Public methods go on `Machine` above the private helpers, with a
Google docstring and full annotations. A renderer, for instance,
follows the shape of `to_mermaid()`:

```python
def to_outline(self) -> str:
    """Render the machine as an indented text outline.

    Returns:
        One line per state, with declared targets indented below it.
    """
    lines = [self.name]
    for s in self.states.values():
        lines.append(f"  {s.label or s.name}")
        for target in s.transitions:
            lines.append(f"    -> {target}")
    return "\n".join(lines)
```

Keep the core guarantee intact in any extension: the observed state
comes from evidence, the expected state is intent only, transitions
are confirmed by detection, and anything
that cannot close deterministically raises `Anomaly` rather than
guessing.

## Pull requests

Keep each pull request to one coherent change, describe the behavior
before and after, and link the issue it addresses when there is one.
If the change alters the public API, say so explicitly in the
description and mark the commit with `!`.

## Releasing

Releases publish both distributions at the same version, from the
manual run of the publish workflow:

1. Keep the changelog Unreleased section up to date as changes land.
   The release refuses to run while it is empty.
2. In GitHub Actions, run **Publish to PyPI** on `main`. Leave
   `bump` on `computed` to let
   [python-semantic-release](https://python-semantic-release.readthedocs.io/)
   pick the version from the Conventional Commits since the last
   `v*` tag: a breaking change or `feat` bumps the minor version
   while on 0.x, `fix` or `perf` the patch. Choose `patch`, `minor`,
   or `major` to override it.
3. The run calls CI, then commits `chore: release X.Y.Z` to `main`
   with both versions, `__version__`, the same-minor pins between
   the distributions, the changelog heading, and `uv.lock`. It tags
   that commit `vX.Y.Z`, pushes both, builds, and uploads both
   distributions. [`scripts/prepare_release.py`](scripts/prepare_release.py)
   does the pins and the changelog heading. Each PyPI project,
   `expect-observe` and `expect-observe-dashboard`, needs its own
   trusted publisher pointing at this repository, the `publish.yml`
   workflow, and the `pypi` environment; a new project is configured
   once as a pending publisher before its first release.
4. Verify both projects on PyPI and a clean install of
   `expect-observe` alone and of `expect-observe[dashboard]`.

Pushing a `vX.Y.Z` tag by hand still publishes that commit as is.
semantic-release is installed from
[`.github/release-requirements.txt`](.github/release-requirements.txt),
pinned with hashes; review a new version before bumping it there.
