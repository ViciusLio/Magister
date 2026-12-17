#!/usr/bin/env bash
# Install the three built wheels into a fresh venv, outside the checkout, and run both demos
# from them. This proves the wheels carry everything the demos need (line YAML, generators,
# fixture repository, Control Room static files) without the source tree on the path.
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
venv/bin/python -m pip install --quiet "$dist"/magister-*.whl "$dist"/magister_data-*.whl \
  "$dist"/magister_sdlc-*.whl
venv/bin/python -m pip check

where=$(venv/bin/python -c "import magister, os; print(os.path.dirname(magister.__file__))")
case "$where" in "$work"/venv/*) ;; *) echo "magister imported from $where, not the venv" >&2; exit 1 ;; esac

version=$(venv/bin/magister version)
echo "magister version: $version"
if [ -n "$expected" ] && [ "$version" != "$expected" ]; then
  echo "expected $expected" >&2
  exit 1
fi
venv/bin/python - "$version" <<'EOF'
import sys
from importlib import metadata, resources

want = sys.argv[1]
for dist in ("magister", "magister-data", "magister-sdlc"):
    got = metadata.version(dist)
    assert got == want, f"{dist} is {got}, magister is {want}"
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
