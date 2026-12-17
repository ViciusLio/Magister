"""Classify the files a change touches, so CI can skip what the change cannot affect.

Reads one changed path per line on stdin and prints GITHUB_OUTPUT lines:

  code=true|false    something other than documentation changed: run every job.
  images=true|false  something the Docker, Codespace and devcontainer jobs build or run changed
                     (src/, packs/, deploy/, .devcontainer/, pyproject.toml, what the images
                     COPY, their workflow files); a tests-only change skips those jobs.
  readme=true|false  a README that ends up in a distribution changed: the build job
                     (twine check --strict on the long description) must run.

A change is documentation only when every path is one of:
  - docs/** except docs/presentation/** (tests/test_presentation.py reads the decks),
  - a Markdown file at the repository root (README.md excepted: it is the core's long
    description, so it counts as "readme"),
  - packs/<pack>/README.md ("readme": it is that pack's long description).
Anything else, including Markdown inside packs/ or src/, counts as code: a test or a
packaged resource may read it. An empty list also counts as code (fail towards running).
Used by .github/workflows/ci.yml; tested by tests/test_ci_scope.py.
"""

from __future__ import annotations

import re
import sys

README = re.compile(r"^(README\.md|packs/[^/]+/README\.md)$")
IMAGES = re.compile(
    r"^(src/|packs/(?![^/]+/tests/)|deploy/|\.devcontainer/|\.github/(workflows|actions)/|"
    r"pyproject\.toml$|\.dockerignore$|README\.md$|LICENSE$|NOTICE$)"
)
DOCS = re.compile(r"^(docs/(?!presentation/).+|[^/]+\.md|LICENSE|NOTICE)$")


def classify(paths: list[str]) -> tuple[bool, bool, bool]:
    """Return (code, readme, images)."""
    paths = [p.strip().replace("\\", "/") for p in paths if p.strip()]
    if not paths:
        return True, False, True
    readme = any(README.match(p) for p in paths)
    code = any(not (README.match(p) or DOCS.match(p)) for p in paths)
    images = any(IMAGES.match(p) for p in paths)
    return code, readme, images


def main() -> int:
    code, readme, images = classify(sys.stdin.read().splitlines())
    print(f"code={str(code).lower()}")
    print(f"images={str(images).lower()}")
    print(f"readme={str(readme).lower()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
