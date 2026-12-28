"""Documentation tests: README and docs code blocks and examples must run."""

import builtins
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
    "long_running_watch.py": "idle",
    "robot_supervisor.py": "charging",
    "state_dependencies.py": "hot",
    "async_login.py": "inbox",
    "desk_limits.py": "shipped",
}


def python_blocks(markdown: str) -> list[str]:
    return re.findall(r"```python\n(.*?)```", markdown, flags=re.DOTALL)


PRINT_COMMENT = re.compile(r"^print\(.*\)  # (?P<output>.+)$")


def run_block(block: str, page: Path) -> dict[int, str]:
    """Run a block and return the last output printed on each line."""
    printed: dict[int, str] = {}

    def recording_print(*args: object) -> None:
        sink = StringIO()
        builtins.print(*args, file=sink, end="")
        printed[sys._getframe(1).f_lineno] = sink.getvalue()
        builtins.print(*args)

    namespace: dict[str, object] = {"__name__": "__main__", "print": recording_print}
    with redirect_stdout(StringIO()):
        exec(compile(block, str(page), "exec"), namespace)
    return printed


@pytest.mark.parametrize("page", [README, *DOCS], ids=lambda path: path.name)
def test_doc_python_blocks_run(page: Path) -> None:
    """Every block runs, and a top-level ``print(...)  # x`` prints x."""
    blocks = python_blocks(page.read_text(encoding="utf-8"))
    assert blocks, page
    for block in blocks:
        printed = run_block(block, page)
        for number, line in enumerate(block.splitlines(), start=1):
            match = PRINT_COMMENT.match(line)
            if match:
                assert printed.get(number) == match["output"], (page.name, line)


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
    assert commented_output == result.stdout.strip().splitlines()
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
