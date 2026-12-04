"""Real models with the user's own API keys (ADR 0007).

Importing this package does not need httpx; building an adapter does (`magister[live]`).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .config import (
    DEFAULT_FILE,
    ENV_VAR,
    ModelsConfig,
    ModelsConfigError,
    ResolvedProvider,
    Secret,
    load_models_config,
    resolve,
    resolve_path,
)
from .presets import PRESETS, Preset

__all__ = [
    "DEFAULT_FILE",
    "ENV_VAR",
    "PRESETS",
    "ModelRegistry",
    "ModelsConfig",
    "ModelsConfigError",
    "Preset",
    "ProviderSummary",
    "ResolvedProvider",
    "Secret",
    "load_models_config",
    "resolve_path",
]


@dataclass(frozen=True)
class ProviderSummary:
    """What `magister models list` shows. Never the key."""

    name: str
    kind: str
    model: str
    host: str
    key_env: str
    key_present: str  # "yes", "no", "not needed" or "invalid ..."
    key_source: str
    budget_usd: float | None
    priced: bool


class ModelRegistry:
    """Providers from one config, with one spend ledger per provider for this process."""

    def __init__(self, config: ModelsConfig, env: Mapping[str, str] | None = None) -> None:
        self._env: Mapping[str, str] = dict(os.environ if env is None else env)
        self._providers = resolve(config, self._env)
        self._ledgers: dict[str, Any] = {}

    @classmethod
    def from_file(
        cls, path: str | os.PathLike[str] | None = None, env: Mapping[str, str] | None = None
    ) -> ModelRegistry:
        environ = dict(os.environ if env is None else env)
        return cls(load_models_config(resolve_path(path, environ)), environ)

    def names(self) -> list[str]:
        return sorted(self._providers)

    def provider(self, name: str) -> ResolvedProvider:
        try:
            return self._providers[name]
        except KeyError:
            known = ", ".join(self.names()) or "none"
            raise ModelsConfigError(
                f"provider {name[:40]!r} is not in the models config (configured: {known})"
            ) from None

    def summaries(self) -> list[ProviderSummary]:
        rows = []
        for name in self.names():
            p = self._providers[name]
            model = p.model or "(not set)"
            if p.key_source == "invalid":
                present = "invalid (not printable ASCII)"
            else:
                present = "yes" if p.key is not None else ("no" if p.requires_key else "not needed")
            rows.append(
                ProviderSummary(
                    name=name,
                    kind=p.kind,
                    model=model,
                    host=urlsplit(p.base_url.replace("${", "").replace("}", "")).hostname or "?",
                    key_env=p.api_key_env or "-",
                    key_present=present,
                    key_source=p.key_source,
                    budget_usd=p.config.budget_usd,
                    priced=p.model is not None and p.price(p.model) is not None,
                )
            )
        return rows

    def adapter(
        self,
        name: str,
        *,
        model: str | None = None,
        max_tokens: int | None = None,
        transport: Any = None,
        sleep: Callable[[float], None] | None = None,
    ) -> Any:
        """Build an adapter (needs httpx). Adapters of the same provider share its ledger."""
        from .adapters import SpendLedger, build_adapter

        provider = self.provider(name)
        ledger = self._ledgers.get(name)
        if ledger is None:
            ledger = self._ledgers[name] = SpendLedger(provider.config.budget_usd)
        kwargs: dict[str, Any] = {}
        if sleep is not None:
            kwargs["sleep"] = sleep
        return build_adapter(
            provider,
            env=self._env,
            ledger=ledger,
            model=model,
            max_tokens=max_tokens,
            transport=transport,
            **kwargs,
        )


def default_models_path() -> Path:
    return resolve_path(None, os.environ)
