"""CI path scoping (.github/scripts/ci_scope.py): documentation skips the heavy jobs, anything a
test or a distribution can read does not."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _classify(paths: list[str]) -> tuple[bool, bool, bool]:
    script = ROOT / ".github" / "scripts" / "ci_scope.py"
    spec = importlib.util.spec_from_file_location("ci_scope", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result: tuple[bool, bool, bool] = module.classify(paths)
    return result


def test_documentation_only_runs_nothing_heavy() -> None:
    docs = ["docs/finops.md", "CHANGELOG.md", "docs/adr/0019.md", "AGENTS.md"]
    assert _classify(docs) == (False, False, False)


def test_readme_runs_only_the_build() -> None:
    assert _classify(["README.md", "docs/x.md"]) == (False, True, True)
    assert _classify(["packs/spec/README.md"]) == (False, True, True)


def test_what_tests_or_packages_read_is_code() -> None:
    for path in [
        "docs/presentation/index.html",  # tests/test_presentation.py reads the decks
        "src/magister/cli.py",
        "packs/spec/docs/guide.md",  # Markdown inside a pack may be a packaged resource
        "tests/test_x.py",
        "deploy/compose.yaml",
        ".github/workflows/ci.yml",
        "pyproject.toml",
    ]:
        assert _classify([path, "docs/x.md"])[0], path


def test_an_empty_change_list_runs_everything() -> None:
    assert _classify([]) == (True, False, True)


def test_tests_only_change_skips_the_image_jobs() -> None:
    assert _classify(["tests/test_x.py", "packs/data/tests/test_y.py"]) == (True, False, False)
    for path in [
        "src/magister/cli.py",
        "packs/sdlc/src/a.py",
        "deploy/compose.yaml",
        ".devcontainer/devcontainer.json",
        "pyproject.toml",
        ".github/workflows/ci.yml",
    ]:
        assert _classify([path])[2], path
