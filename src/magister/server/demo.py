"""Demo mode of the Control Room (`magister serve --demo`): a visible banner and a panel that
lists the demo people, so a presenter can sign in as each of them in a private window.

It adds no way to act as another identity: every action still needs that person's own token,
checked by the same code as always. What demo mode adds, and only on a loopback server:

- `--demo`: a "DEMO, not for real use" banner on every page and a panel listing the people
  and their roles. An `demo.started` record goes to the engine's control chain at start.
- `--demo-tokens FILE` (needs `--demo`): the panel also shows each person's token, read from a
  JSON file `{"anna": "<token>", ...}` (what `deploy/magister_demo.py` writes). A token is
  shown only if its SHA-256 digest is the one the config holds for that person, so the panel
  can only show tokens that already work; it is shown only to a signed-in person, from a
  loopback client, never cached.

The server refuses to start in demo mode with a non-loopback bind, `--allow-remote`, or a
public origin that is not loopback (ADR 0020). See docs/demo.md.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, Request

from ..engine import SYSTEM
from ..principals import Permission
from .config import ConfigError, ServerConfig, constant_time_equals, hash_token, is_loopback
from .identity_config import DEMO_REFUSAL, identity_provider_kind

log = logging.getLogger("magister.server")
MAX_TOKENS_BYTES = 64 * 1024


@dataclass(frozen=True)
class DemoMode:
    """Demo mode settings for one server process."""

    port: int | None = None
    tokens: Mapping[str, str] = field(default_factory=dict)  # id -> token, digest-checked

    @property
    def tokens_shown(self) -> bool:
        return bool(self.tokens)


def check_demo(host: str, *, allow_remote: bool, config: ServerConfig) -> None:
    """Demo mode is for one presenter's machine: loopback bind and origin only."""
    if not is_loopback(host):
        raise ConfigError(f"--demo needs a loopback bind (127.0.0.1), not {host!r}")
    if allow_remote or config.remote:
        raise ConfigError("--demo cannot be used with --allow-remote or a public origin")
    # The demo shows the demo people's tokens: it needs the token identity provider (ADR 0020
    # decision 15, ADR 0021 decision A). Behind a header-trusting proxy every remote user would
    # be a loopback client.
    provider = identity_provider_kind(config)
    if provider == "trusted_header":
        raise ConfigError(DEMO_REFUSAL)
    if provider != "tokens":  # any provider added later: refused until reviewed
        raise ConfigError(f"--demo needs the token identity provider, not {provider!r}")


def load_demo_tokens(path: Path, config: ServerConfig) -> dict[str, str]:
    """The tokens of a demo tokens file that match the config's digests. A token whose digest
    differs (an override in .env, a stale file) is left out and named in the log; a file
    where nothing matches is refused."""
    try:
        if path.stat().st_size > MAX_TOKENS_BYTES:
            raise ConfigError(f"{path}: larger than {MAX_TOKENS_BYTES} bytes")
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"cannot read the demo tokens file: {type(exc).__name__}") from None
    if not isinstance(raw, dict):
        raise ConfigError("the demo tokens file must be a JSON object {id: token}")
    digests = {p.id.casefold(): p.token_sha256 for p in config.principals if p.kind == "human"}
    tokens: dict[str, str] = {}
    for pid, token in raw.items():
        key = str(pid).casefold()
        digest = digests.get(key)
        if not isinstance(token, str) or digest is None:
            continue
        if constant_time_equals(hash_token(token), digest):
            tokens[key] = token
        else:
            log.warning("demo token for '%s' does not match the config; not shown", key[:64])
    if not tokens:
        raise ConfigError("no token in the demo tokens file matches the config's digests")
    return tokens


def enable_demo(app: FastAPI, mode: DemoMode) -> None:
    """Switch demo mode on for an app built by `create_app`, and record it."""
    state = app.state.magister
    if state.room.connectors.opened:  # ADR 0031: also for an app built without `demo=True`
        raise ConfigError("connectors: refused in demo mode (a demo person approves nothing)")
    state.room.engine.control_log().append(
        "demo.started",
        SYSTEM.id,
        tokens_shown=mode.tokens_shown,
        personas=sorted(mode.tokens) if mode.tokens else [],
    )
    app.state.magister_demo = mode
    # Every run started from now on carries `demo: true` in its run.started record and state:
    # a demonstration, never evidence of separation of duties (Architect, 2026-12-17).
    state.room.demo = True
    log.warning("DEMO MODE: not for real use%s", " (tokens shown)" if mode.tokens else "")


def demo_mode(request: Request) -> DemoMode | None:
    return getattr(request.app.state, "magister_demo", None)


def loopback_client(request: Request) -> bool:
    return request.client is not None and is_loopback(request.client.host)


def permissions_of(role_permissions: frozenset[Permission]) -> list[str]:
    return sorted(p.value for p in role_permissions)


__all__ = [
    "DemoMode",
    "check_demo",
    "demo_mode",
    "enable_demo",
    "load_demo_tokens",
    "loopback_client",
]
