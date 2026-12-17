"""Documentation tests: README and docs code blocks and examples must run."""

import re
import subprocess
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import pytest

from expect_observe_dashboard.server import (
    DASHBOARD_ANNOUNCEMENT,
    DEFAULT_DASHBOARD_URL,
)

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
DOCS = sorted((ROOT / "docs").glob("*.md"))
EXAMPLES = sorted((ROOT / "examples").glob("*.py"))

EXPECTED_OUTPUT = {
    "quickstart.py": "inbox",
    "login_with_code.py": "inbox",
    "confirmed_send.py": "sent_and_confirmed",
    "form_submission.py": "success",
    "perpetual_watch.py": "idle",
    "robot_supervisor.py": "charging",
    "state_dependencies.py": "hot",
    "async_login.py": "inbox",
    "desk_limits.py": "shipped",
}


def python_blocks(markdown: str) -> list[str]:
    return re.findall(r"```python\n(.*?)```", markdown, flags=re.DOTALL)


@pytest.mark.parametrize("page", [README, *DOCS], ids=lambda path: path.name)
def test_doc_python_blocks_run(page: Path, tmp_path: Path) -> None:
    blocks = python_blocks(page.read_text(encoding="utf-8"))
    assert blocks, page
    for index, block in enumerate(blocks):
        # A block that starts a dashboard binds a port for the life
        # of the process. Run it in a subprocess so the port is
        # released when the block ends, and the example can bind the
        # default port afterwards.
        if "dashboard=" in block:
            script = tmp_path / f"block_{index}.py"
            script.write_text(block, encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(script)],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            assert result.returncode == 0, result.stderr
            continue
        namespace: dict[str, object] = {"__name__": "__main__"}
        with redirect_stdout(StringIO()):
            exec(compile(block, str(page), "exec"), namespace)


def test_readme_quickstart_matches_example() -> None:
    blocks = python_blocks(README.read_text(encoding="utf-8"))
    example = (ROOT / "examples" / "quickstart.py").read_text(encoding="utf-8")
    assert blocks[0].strip() == example.strip()


def test_readme_print_comments_match_example_output() -> None:
    example = (ROOT / "examples" / "quickstart.py").read_text(encoding="utf-8")
    commented_output = []
    lines = example.splitlines()
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("print("):
            continue
        indent = line[: len(line) - len(line.lstrip())]
        for following in lines[index + 1 :]:
            prefix = f"{indent}# "
            if not following.startswith(prefix):
                break
            commented_output.append(following[len(prefix) :])
    result = subprocess.run(
        [sys.executable, str(ROOT / "examples" / "quickstart.py")],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    # run(dashboard=True) prints the dashboard URL between the
    # diagram print and the final state print. The comments cover
    # those two prints. The announcement sits between them.
    expected = commented_output
    if "dashboard=True" in example:
        announcement = DASHBOARD_ANNOUNCEMENT.format(url=DEFAULT_DASHBOARD_URL)
        expected = [*commented_output[:-1], announcement, commented_output[-1]]
    assert expected == result.stdout.strip().splitlines()
    assert commented_output[-1] == "inbox"


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda path: path.name)
def test_example_runs(example: Path, tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, str(example)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert EXPECTED_OUTPUT[example.name] in result.stdout


def test_public_text_has_no_em_dash() -> None:
    paths = [README, ROOT / "CONTRIBUTING.md", *DOCS, *EXAMPLES]
    for path in paths:
        assert "—" not in path.read_text(encoding="utf-8"), path
