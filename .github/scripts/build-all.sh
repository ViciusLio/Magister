#!/usr/bin/env bash
# Build an sdist and a wheel for the core and for every pack (any packs/*/pyproject.toml),
# into one folder. A new pack needs no workflow edit.
#
# usage: build-all.sh OUT_DIR
set -euo pipefail

out=$1
mkdir -p "$out"
python -m build --outdir "$out" .
for pyproject in packs/*/pyproject.toml; do
  python -m build --outdir "$out" "$(dirname "$pyproject")"
done
ls -l "$out"
