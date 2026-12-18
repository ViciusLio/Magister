"""`magister models list` and `magister models check` (ADR 0007). Never prints a key."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, TextIO

from ..errors import MagisterError
from . import ModelRegistry
from .config import ModelsConfigError

CHECK_SYSTEM = "You are a connectivity check. Reply with the single word: ok"
CHECK_PROMPT = "ping"
CHECK_MAX_TOKENS = 16


def _clean(text: str, limit: int = 60) -> str:
    return "".join(
        ch if ch.isprintable() and not 0xD800 <= ord(ch) <= 0xDFFF else "?" for ch in text
    )[:limit]


def redact(text: str, secrets: list[str]) -> str:
    try:  # the adapters module needs httpx only to build adapters, not to redact
        from .adapters import redact as _redact
    except ImportError:  # pragma: no cover
        return "provider error (details hidden)"
    return _redact(text, secrets)


def list_models(registry: ModelRegistry, out: TextIO) -> int:
    rows = registry.summaries()
    if not rows:
        print("no providers configured", file=out)
        return 0
    header = f"{'provider':<12} {'kind':<9} {'model':<34} {'host':<36} {'key env':<20} key"
    print(header, file=out)
    for r in rows:
        key = r.key_present + (" (inline)" if r.key_source == "inline" else "")
        extra = []
        if r.budget_usd is not None:
            extra.append(f"cap ${r.budget_usd:g}")
        if registry.ledger_store is not None:
            extra.append(f"spent ${registry.ledger(r.name).spent_usd:.6f}")
        if not r.priced:
            extra.append("price unknown")
        print(
            f"{_clean(r.name, 12):<12} {r.kind:<9} {_clean(r.model, 34):<34} "
            f"{_clean(r.host, 36):<36} {_clean(r.key_env, 20):<20} {key}"
            + (f"  [{', '.join(extra)}]" if extra else ""),
            file=out,
        )
    return 0


def check_models(
    registry: ModelRegistry,
    out: TextIO,
    *,
    provider: str | None = None,
    model: str | None = None,
    build: Callable[..., Any] | None = None,
) -> int:
    """One tiny real call per provider. Exit code 1 if any fails."""
    names = [provider] if provider else registry.names()
    if not names:
        print("no providers configured", file=out)
        return 1
    status = 0
    make = build or registry.adapter
    for name in names:
        started = time.monotonic()
        adapter: Any = None
        try:
            adapter = make(name, model=model, max_tokens=CHECK_MAX_TOKENS)
            response = adapter.complete(
                system=CHECK_SYSTEM, prompt=CHECK_PROMPT, station_id="models.check"
            )
        except Exception as exc:  # one broken provider must not stop the others
            status = 1
            ms = int((time.monotonic() - started) * 1000)
            secrets = []
            try:
                key = registry.provider(name).key
                secrets = [key.reveal()] if key is not None else []
            except ModelsConfigError:
                pass
            text = str(exc) if isinstance(exc, MagisterError) else type(exc).__name__
            text = redact(text, secrets)
            print(f"FAIL  {_clean(name, 20):<12} {ms:>6} ms  {_clean(text, 200)}", file=out)
            continue
        finally:
            if adapter is not None and hasattr(adapter, "close"):
                adapter.close()
        print(
            f"ok    {_clean(name, 20):<12} {response.latency_ms:>6} ms  "
            f"{_clean(response.model_version, 40)}  tokens {response.tokens_in}/"
            f"{response.tokens_out}  ${response.cost_usd:.6f} ({response.cost_basis})",
            file=out,
        )
    return status
