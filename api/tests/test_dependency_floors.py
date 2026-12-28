import tomllib
from pathlib import Path

from packaging.requirements import Requirement


def test_mcp_floor_forces_an_upgrade_from_releases_without_method_middleware():
    """`pip install -e api` keeps an installed version that still satisfies the range."""
    pyproject = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    requirements = map(Requirement, pyproject["project"]["dependencies"])
    mcp = next(requirement for requirement in requirements if requirement.name == "mcp")

    assert not mcp.specifier.contains("2.3.0")
    assert mcp.specifier.contains("2.4.0")
