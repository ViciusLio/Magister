#!/usr/bin/env bash
# One-time setup of the SDLC check boundary (ADR 0014), for a disposable Linux machine such as
# a GitHub Codespace, a devcontainer or a CI runner. Run as root:
#
#   sudo bash packs/sdlc/scripts/setup-check-user.sh "$(id -un)"
#
# It is idempotent: run it again after every restart (the firewall rule is not persistent).
# What it does, and nothing else:
#   1. creates the system user CHECK_USER (default magister-check): no home, no login shell,
#      no supplementary groups, no sudo;
#   2. lets ENGINE_USER run commands as CHECK_USER (never as root) without a password, in
#      /etc/sudoers.d/magister-sdlc-check (checked with visudo before it is installed);
#   3. rejects every IPv4 and IPv6 packet CHECK_USER sends (iptables/ip6tables owner match),
#      loopback included; needs CAP_NET_ADMIN, which some containers do not have;
#   4. in a Codespace, removes "other" access to /workspaces/.codespaces (it holds the
#      Codespace's tokens).
# Magister never assumes any of this worked: `magister demo sdlc --check-user` proves it first.
set -euo pipefail

ENGINE_USER="${1:?usage: setup-check-user.sh ENGINE_USER [CHECK_USER]}"
CHECK_USER="${2:-magister-check}"

if [ "$(id -u)" != 0 ]; then
  echo "error: run as root (sudo)" >&2
  exit 2
fi
if ! id -u "$ENGINE_USER" >/dev/null 2>&1; then
  echo "error: no user $ENGINE_USER" >&2
  exit 2
fi
case "$CHECK_USER" in
  ""|root|"$ENGINE_USER") echo "error: the check user must be a new, dedicated account" >&2; exit 2 ;;
esac
if ! [[ "$CHECK_USER" =~ ^[a-z_][a-z0-9_-]{0,30}$ ]]; then
  echo "error: invalid user name" >&2
  exit 2
fi

# 1. the user
if ! id -u "$CHECK_USER" >/dev/null 2>&1; then
  useradd --system --user-group --no-create-home --home-dir /nonexistent \
    --shell /usr/sbin/nologin "$CHECK_USER"
fi
usermod -G "" "$CHECK_USER"
if [ "$(id -u "$CHECK_USER")" = 0 ] || [ "$(id -u "$CHECK_USER")" = "$(id -u "$ENGINE_USER")" ]; then
  echo "error: $CHECK_USER must not share a uid with root or $ENGINE_USER" >&2
  exit 2
fi

# 2. sudo: the engine may become the check user, nothing more
rule="/etc/sudoers.d/magister-sdlc-check"
tmp="$(mktemp)"
printf '%s ALL=(%s) NOPASSWD: ALL\n' "$ENGINE_USER" "$CHECK_USER" > "$tmp"
chmod 0440 "$tmp"
if command -v visudo >/dev/null 2>&1; then
  visudo -cf "$tmp" >/dev/null
fi
mv "$tmp" "$rule"

# 3. no network for the check user
net_ok=1
for tool in iptables ip6tables; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "warning: $tool not installed: the check user keeps network access" >&2
    net_ok=0
    continue
  fi
  if ! "$tool" -C OUTPUT -m owner --uid-owner "$CHECK_USER" -j REJECT 2>/dev/null; then
    if ! "$tool" -I OUTPUT 1 -m owner --uid-owner "$CHECK_USER" -j REJECT; then
      echo "warning: $tool refused the rule (no CAP_NET_ADMIN?): the check user keeps network access" >&2
      net_ok=0
    fi
  fi
done

# 4. Codespace tokens
if [ -d /workspaces/.codespaces ]; then
  chmod o-rwx /workspaces/.codespaces
fi

echo "check user $CHECK_USER ready for $ENGINE_USER (network isolated: $([ $net_ok = 1 ] && echo yes || echo NO))"
echo "prove it with: magister demo sdlc --check-user $CHECK_USER"
