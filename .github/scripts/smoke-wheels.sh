#!/usr/bin/env bash
# Install every built wheel (the core and all packs) into a fresh venv, outside the checkout,
# load every pack's demos and lines from it, and run the two reference demos (data, SDLC). This
# proves the wheels carry what the demos need without the source tree on the path.
#
# usage: smoke-wheels.sh DIST_DIR [EXPECTED_VERSION]
set -euo pipefail

dist=$(cd "$1" && pwd)
expected=${2:-}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"  # never the checkout: nothing may be imported from src/

python -m venv venv
venv/bin/python -m pip install --quiet --upgrade pip
venv/bin/python -m pip install --quiet "$dist"/*.whl  # dependencies from PyPI
venv/bin/python -m pip check

where=$(venv/bin/python -c "import magister, os; print(os.path.dirname(magister.__file__))")
case "$where" in "$work"/venv/*) ;; *) echo "magister imported from $where, not the venv" >&2; exit 1 ;; esac

version=$(venv/bin/magister version)
echo "magister version: $version"
if [ -n "$expected" ] && [ "$version" != "$expected" ]; then
  echo "expected $expected" >&2
  exit 1
fi
venv/bin/python - "$version" "$dist" <<'EOF'
import sys
from importlib import metadata, resources
from pathlib import Path

want, dist = sys.argv[1], Path(sys.argv[2])
names = sorted({w.name.split("-")[0].replace("_", "-") for w in dist.glob("*.whl")})
for name in names:
    got = metadata.version(name)
    assert got == want, f"{name} is {got}, magister is {want}"
print(f"{len(names)} distributions installed at {want}: {', '.join(names)}")

# Every pack's demos and hosted lines import from the installed wheels.
for group in ("magister.demos", "magister.lines"):
    for ep in metadata.entry_points(group=group):
        ep.load()
        print(f"loaded {group}: {ep.name} ({ep.dist.name if ep.dist else '?'})")

# The two reference use cases of the beta need these files at run time.
for pkg, name in [
    ("magister.server", "static/index.html"),
    ("magister.server", "static/app.js"),
    ("magister_data", "retail_sales.line.yaml"),
    ("magister_data", "sim_script.yaml"),
    ("magister_sdlc", "change_request.line.yaml"),
    ("magister_sdlc", "fixture_repo/pricing.py"),
]:
    assert (resources.files(pkg) / name).is_file(), f"{pkg}/{name} missing from the wheel"
print("package data present")
EOF

venv/bin/magister demo data --out "$work/data"
venv/bin/magister audit verify --db "$work/data/audit.db" --require-sealed

venv/bin/magister demo sdlc --persona careful --workdir "$work/sdlc"
test -f "$work/sdlc/bitbucket_outbox/SHOP-142.pr.json"
echo "wheels OK"
