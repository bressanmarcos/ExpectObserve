"""Documentation tests: README and docs code blocks and examples must run."""

import re
import subprocess
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import pytest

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
}


def python_blocks(markdown: str) -> list[str]:
    return re.findall(r"```python\n(.*?)```", markdown, flags=re.DOTALL)


@pytest.mark.parametrize("page", [README, *DOCS], ids=lambda path: path.name)
def test_doc_python_blocks_run(page: Path) -> None:
    blocks = python_blocks(page.read_text(encoding="utf-8"))
    assert blocks, page
    for block in blocks:
        namespace = {"__name__": "__main__"}
        with redirect_stdout(StringIO()):
            exec(compile(block, str(page), "exec"), namespace)


def test_readme_quickstart_matches_example() -> None:
    blocks = python_blocks(README.read_text(encoding="utf-8"))
    example = (ROOT / "examples" / "quickstart.py").read_text(encoding="utf-8")
    assert blocks[0].strip() == example.strip()


def test_readme_diagram_matches_example_output() -> None:
    markdown = README.read_text(encoding="utf-8")
    diagram = re.search(r"```mermaid\n(.*?)```", markdown, flags=re.DOTALL)
    assert diagram is not None
    result = subprocess.run(
        [sys.executable, str(ROOT / "examples" / "quickstart.py")],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    printed_diagram, _, final_state = result.stdout.strip().rpartition("\n")
    assert diagram.group(1).strip() == printed_diagram.strip()
    assert final_state.strip() == "inbox"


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
