"""Check the built distributions of the core and of every pack, before anything is published.

usage: python .github/scripts/check_dists.py DIST_DIR [--tag vX.Y.Z]

The projects are discovered, not listed: the repository root and every `packs/*/pyproject.toml`.
For each one, DIST_DIR must hold exactly one wheel and one sdist. Everything else is read from
the wheels' own metadata, so a pack can declare its version however it likes:

- every distribution carries the same version (and, with --tag, the tag's version, in
  canonical PEP 440 form);
- a requirement on another distribution of this release (`magister`, or a pack another pack
  builds on) admits this version and excludes the next minor release (`magister>=X.Y.0b1,<X.Y+1`);
- a pack's distribution is named `magister-<name>`;
- every git-tracked file under a project's `src/` is inside its wheel (line YAML, fixtures,
  static files): package data that silently stays behind breaks the demos only after install.

Writes `version`, `prerelease` and `names` to $GITHUB_OUTPUT when that is set.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import zipfile
from email.parser import Parser
from pathlib import Path

import tomllib
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name, parse_sdist_filename, parse_wheel_filename
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]


def projects() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for pyproject in [ROOT / "pyproject.toml", *sorted(ROOT.glob("packs/*/pyproject.toml"))]:
        name = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["name"]
        found[canonicalize_name(name)] = pyproject.parent
    return found


def wheel_metadata(wheel: Path) -> tuple[dict[str, list[str]], list[str]]:
    with zipfile.ZipFile(wheel) as zf:
        names = zf.namelist()
        meta_name = next(n for n in names if n.endswith(".dist-info/METADATA"))
        msg = Parser().parsestr(zf.read(meta_name).decode("utf-8"))
    fields: dict[str, list[str]] = {}
    for key, value in msg.items():
        fields.setdefault(key, []).append(value)
    return fields, names


def tracked_package_files(project: Path) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "src"],  # noqa: S607  (git from PATH, as in CI)
        cwd=project,
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8")
    return [p.removeprefix("src/") for p in out.split("\0") if p and "/__pycache__/" not in p]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("dist", type=Path)
    parser.add_argument("--tag")
    args = parser.parse_args()

    errors: list[str] = []
    expected = projects()
    wheels: dict[str, Path] = {}
    sdists: dict[str, Path] = {}
    for f in sorted(args.dist.iterdir()):
        if f.suffix == ".whl":
            name = parse_wheel_filename(f.name)[0]
            target = wheels
        elif f.name.endswith(".tar.gz"):
            name = parse_sdist_filename(f.name)[0]
            target = sdists
        else:
            errors.append(f"unexpected file in {args.dist}: {f.name}")
            continue
        if name in target:
            errors.append(f"two files for {name}: {target[name].name} and {f.name}")
        target[name] = f
    for name in expected:
        for kind, got in (("wheel", wheels), ("sdist", sdists)):
            if name not in got:
                errors.append(f"no {kind} for {name} ({expected[name].relative_to(ROOT)})")
    for name in set(wheels) | set(sdists):
        if name not in expected:
            errors.append(f"{name} is built but is not a project of this repository")
    for name, path in expected.items():
        if path != ROOT and not name.startswith("magister-"):
            errors.append(f"{path.relative_to(ROOT)}: a pack's distribution is magister-<name>")
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1

    versions: dict[str, Version] = {}
    requires: dict[str, list[Requirement]] = {}
    for name, wheel in wheels.items():
        fields, members = wheel_metadata(wheel)
        versions[name] = Version(fields["Version"][0])
        requires[name] = [Requirement(r) for r in fields.get("Requires-Dist", [])]
        missing = [p for p in tracked_package_files(expected[name]) if p not in members]
        if missing:
            errors.append(f"{name}: tracked files missing from the wheel: {missing}")

    distinct = set(versions.values())
    if len(distinct) != 1:
        errors.append(f"the distributions do not share one version: {versions}")
        print("\n".join(errors), file=sys.stderr)
        return 1
    version = distinct.pop()
    if args.tag is not None:
        tag = args.tag.removeprefix("v")
        if tag != str(version):
            errors.append(f"tag {args.tag} does not match the distributions' version {version}")
        elif str(Version(tag)) != tag:
            errors.append(f"tag {args.tag} is not canonical PEP 440 ({Version(tag)})")

    next_minor = Version(f"{version.major}.{version.minor + 1}.0")
    for name, reqs in requires.items():
        for req in reqs:
            dep = canonicalize_name(req.name)
            if dep not in versions or req.marker is not None:
                continue
            if not req.specifier.contains(version, prereleases=True):
                errors.append(f"{name} requires {req}, which excludes this release ({version})")
            if req.specifier.contains(next_minor, prereleases=True):
                errors.append(f"{name} requires {req}: add an upper bound (<{next_minor})")

    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    names = sorted(versions)
    print(f"{len(names)} distributions at {version}: {', '.join(names)}")
    if out := os.environ.get("GITHUB_OUTPUT"):
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"version={version}\n")
            fh.write(f"prerelease={str(version.is_prerelease).lower()}\n")
            fh.write(f"names={' '.join(names)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
