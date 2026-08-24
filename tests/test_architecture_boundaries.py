"""Guard the single-application source and Docker boundaries."""

import ast
from pathlib import Path


def test_application_has_no_retired_service_imports() -> None:
    retired = {"bot", "parser", "dashboard"}
    offenders: list[str] = []
    for path in Path("src/job_matching").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import) and any(
                alias.name.split(".", 1)[0] in retired for alias in node.names
            ):
                offenders.append(str(path))
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.split(".", 1)[0] in retired
            ):
                offenders.append(str(path))
    assert offenders == []


def test_repository_has_one_root_docker_surface() -> None:
    assert Path("Dockerfile").is_file()
    assert sorted(Path(".").glob("*Dockerfile*")) == [Path("Dockerfile")]
    assert Path("compose.yaml").is_file()
    assert not list(Path(".").glob("docker-compose*.yml"))
    for retired_path in ("bot", "parser", "dashboard", "dashboard.py"):
        assert not Path(retired_path).exists()
