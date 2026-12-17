#!/usr/bin/env bash
# Throw-away configuration for testing the production image and chart in CI: one random token,
# its SHA-256 digest in a server config, a random audit key. Nothing here is a real credential:
# it exists for one workflow run and is never stored.
#
# usage: prod-fixture.sh OUT_DIR   -> OUT_DIR/server.yaml, OUT_DIR/audit.key, OUT_DIR/token
set -euo pipefail

out=$1
mkdir -p "$out"
umask 077
token=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
digest=$(printf '%s' "$token" | sha256sum | cut -d' ' -f1)
printf '%s' "$token" > "$out/token"
python3 -c 'import secrets; print(secrets.token_hex(32))' > "$out/audit.key"
cat > "$out/server.yaml" <<YAML
principals:
  - id: ci-architect
    role: architect
    token_sha256: "$digest"
public_origin: https://magister.example.org
YAML
chmod 644 "$out/server.yaml"
echo "fixture written to $out"
