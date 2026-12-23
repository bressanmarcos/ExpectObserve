"""Release steps semantic-release cannot do, run as its build command.

semantic-release computes ``NEW_VERSION`` from the commits, writes it
to both ``pyproject.toml`` files and ``__version__``, and commits what
this script leaves behind. This script moves the same-minor pins
between the two distributions, opens the version's changelog section
under ``Unreleased``, and refuses to release with an empty
``Unreleased`` section. It checks everything before writing anything.
"""

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = ROOT / "CHANGELOG.md"
PINS = {
    ROOT / "packages/expect-observe/pyproject.toml": "expect-observe-dashboard",
    ROOT / "packages/expect-observe-dashboard/pyproject.toml": "expect-observe",
}
UNRELEASED = "## [Unreleased]\n"


def main() -> None:
    """Apply the pins and the changelog heading for ``NEW_VERSION``."""
    version = os.environ["NEW_VERSION"]
    match = re.fullmatch(r"(\d+)\.(\d+)\.\d+", version)
    if match is None:
        sys.exit(f"NEW_VERSION {version!r} is not a plain X.Y.Z version")
    major, minor = int(match[1]), int(match[2])
    pin = f">={major}.{minor},<{major}.{minor + 1}"
    updates = {path: pinned(path, dependency, pin) for path, dependency in PINS.items()}
    updates[CHANGELOG] = with_section(CHANGELOG.read_text(), version)
    for path, text in updates.items():
        path.write_text(text)


def pinned(path: Path, dependency: str, pin: str) -> str:
    """Return ``path`` with its one same-minor pin on ``dependency`` moved."""
    pattern = rf'"{re.escape(dependency)}>=\d+\.\d+,<\d+\.\d+"'
    text, count = re.subn(pattern, f'"{dependency}{pin}"', path.read_text())
    if count != 1:
        sys.exit(f"expected one {dependency} pin in {path}, found {count}")
    return text


def with_section(text: str, version: str) -> str:
    """Return the changelog with ``## [version]`` right under ``Unreleased``."""
    if text.count(UNRELEASED) != 1:
        sys.exit("CHANGELOG.md needs exactly one ## [Unreleased] heading")
    before, after = text.split(UNRELEASED)
    if f"## [{version}]" in after:
        sys.exit(f"CHANGELOG.md already has a {version} section")
    if not after.split("\n## [", 1)[0].strip():
        sys.exit("the Unreleased section of CHANGELOG.md is empty")
    return f"{before}{UNRELEASED}\n## [{version}]\n{after}"


if __name__ == "__main__":
    main()
