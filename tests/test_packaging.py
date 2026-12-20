import tomllib
from pathlib import Path

ROOT = Path(__file__).parent.parent
CORE = ROOT / "packages/expect-observe"
DASHBOARD = ROOT / "packages/expect-observe-dashboard"


def load_pyproject(path: Path) -> dict:
    return tomllib.loads(path.read_text())


def test_root_is_a_workspace_of_the_two_distributions() -> None:
    root = load_pyproject(ROOT / "pyproject.toml")

    assert "project" not in root
    assert root["tool"]["uv"]["workspace"]["members"] == ["packages/*"]
    assert sorted(
        path.name
        for path in (ROOT / "packages").iterdir()
        if path.is_dir() and path.name != "__pycache__"
    ) == [
        "expect-observe",
        "expect-observe-dashboard",
    ]
    assert not (ROOT / "src").exists()


def test_dashboard_is_separate_distribution() -> None:
    core = load_pyproject(CORE / "pyproject.toml")
    dashboard = load_pyproject(DASHBOARD / "pyproject.toml")

    assert core["project"]["name"] == "expect-observe"
    assert core["project"]["dependencies"] == []
    assert core["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == [
        "src/expect_observe"
    ]
    assert dashboard["project"]["name"] == "expect-observe-dashboard"
    assert dashboard["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == [
        "src/expect_observe_dashboard"
    ]
    for project in (core, dashboard):
        assert project["tool"]["hatch"]["build"]["targets"]["sdist"][
            "only-include"
        ] == ["src", "pyproject.toml"]
    assert (DASHBOARD / "src/expect_observe_dashboard/assets/index.html").is_file()
    assert not (CORE / "src/expect_observe/assets").exists()


def test_readme_and_license_live_only_at_the_root() -> None:
    assert (ROOT / "README.md").is_file()
    assert (ROOT / "LICENSE").is_file()
    for package in (CORE, DASHBOARD):
        project = load_pyproject(package / "pyproject.toml")
        assert not (package / "README.md").exists()
        assert not (package / "LICENSE").exists()
        assert project["project"]["dynamic"] == ["readme"]
        hatch = project["tool"]["hatch"]
        assert "path" not in hatch["metadata"]["hooks"]["custom"]
        assert hatch["build"]["targets"]["sdist"]["force-include"] == {
            "../../README.md": "README.md",
            "../../LICENSE": "LICENSE",
        }


def test_both_packages_carry_the_same_readme_hook() -> None:
    core_hook = (CORE / "hatch_build.py").read_bytes()
    assert core_hook == (DASHBOARD / "hatch_build.py").read_bytes()


def test_dashboard_extra_is_real_dependency_same_version() -> None:
    core = load_pyproject(CORE / "pyproject.toml")
    dashboard = load_pyproject(DASHBOARD / "pyproject.toml")

    assert core["project"]["version"] == dashboard["project"]["version"]
    extra = core["project"]["optional-dependencies"]["dashboard"]
    assert len(extra) == 1
    assert extra[0].startswith("expect-observe-dashboard>=")
    dependencies = dashboard["project"]["dependencies"]
    assert len(dependencies) == 1
    assert dependencies[0].startswith("expect-observe>=")
    assert "dashboard" not in dependencies[0]
