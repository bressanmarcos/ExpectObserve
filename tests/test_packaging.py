import tomllib
from pathlib import Path

ROOT = Path(__file__).parent.parent


def load_pyproject(path: Path) -> dict:
    return tomllib.loads(path.read_text())


def test_dashboard_is_separate_distribution() -> None:
    core = load_pyproject(ROOT / "pyproject.toml")
    dashboard = load_pyproject(ROOT / "packages/dashboard/pyproject.toml")

    assert core["project"]["name"] == "expect-observe"
    assert core["project"]["dependencies"] == []
    assert core["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == [
        "src/expect_observe"
    ]
    assert core["tool"]["uv"]["workspace"]["members"] == ["packages/dashboard"]

    assert dashboard["project"]["name"] == "expect-observe-dashboard"
    assert dashboard["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == [
        "src/expect_observe_dashboard"
    ]
    assert not (ROOT / "src/expect_observe_dashboard").exists()
    assert (
        ROOT / "packages/dashboard/src/expect_observe_dashboard/assets/index.html"
    ).is_file()


def test_dashboard_extra_is_real_dependency_same_version() -> None:
    core = load_pyproject(ROOT / "pyproject.toml")
    dashboard = load_pyproject(ROOT / "packages/dashboard/pyproject.toml")

    assert core["project"]["version"] == dashboard["project"]["version"]
    extra = core["project"]["optional-dependencies"]["dashboard"]
    assert len(extra) == 1
    assert extra[0].startswith("expect-observe-dashboard>=")
    dependencies = dashboard["project"]["dependencies"]
    assert len(dependencies) == 1
    assert dependencies[0].startswith("expect-observe>=")
    assert "dashboard" not in dependencies[0]
