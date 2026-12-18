"""Real models with the user's own API keys (ADR 0007).

Importing this package does not need httpx; building an adapter does (`magister[live]`).
"""

from __future__ import annotations

import logging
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
from .ledger import Ledger, SpendLedger, SqliteLedgerStore
from .presets import PRESETS, Preset
from .router import ModelRouter

log = logging.getLogger("magister.live")

__all__ = [
    "DEFAULT_FILE",
    "ENV_VAR",
    "PRESETS",
    "Ledger",
    "ModelRegistry",
    "ModelRouter",
    "ModelsConfig",
    "ModelsConfigError",
    "Preset",
    "ProviderSummary",
    "ResolvedProvider",
    "Secret",
    "SpendLedger",
    "SqliteLedgerStore",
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
    """Providers from one config, with one spend ledger per provider.

    `ledger`: an SQLite file (or an open `SqliteLedgerStore`) where spend persists across
    processes (ADR 0010); the Control Room passes its database. Without it, each provider's
    ledger lives in this process's memory (ADR 0007)."""

    def __init__(
        self,
        config: ModelsConfig,
        env: Mapping[str, str] | None = None,
        *,
        ledger: str | os.PathLike[str] | SqliteLedgerStore | None = None,
    ) -> None:
        self._env: Mapping[str, str] = dict(os.environ if env is None else env)
        self._providers = resolve(config, self._env)
        self._tiers = dict(config.tiers)
        self._ledgers: dict[str, Ledger] = {}
        if ledger is None or isinstance(ledger, SqliteLedgerStore):
            self.ledger_store = ledger
        else:
            self.ledger_store = SqliteLedgerStore(Path(ledger))
        if self.ledger_store is not None:
            for orphan in sorted(set(self.ledger_store.providers()) - set(self._providers)):
                log.warning(
                    "spend ledger: provider %s has recorded spend but is not in the models "
                    "config; if it was renamed, its spend does not count against the new "
                    "name's cap",
                    orphan[:40],
                )

    @classmethod
    def from_file(
        cls,
        path: str | os.PathLike[str] | None = None,
        env: Mapping[str, str] | None = None,
        *,
        ledger: str | os.PathLike[str] | SqliteLedgerStore | None = None,
    ) -> ModelRegistry:
        environ = dict(os.environ if env is None else env)
        return cls(load_models_config(resolve_path(path, environ)), environ, ledger=ledger)

    def ledger(self, name: str) -> Ledger:
        """The spend ledger of a configured provider (shared by all its adapters)."""
        provider = self.provider(name)
        found = self._ledgers.get(name)
        if found is None:
            cap = provider.config.budget_usd
            found = (
                self.ledger_store.ledger(name, cap)
                if self.ledger_store is not None
                else SpendLedger(cap)
            )
            self._ledgers[name] = found
        return found

    def close(self) -> None:
        if self.ledger_store is not None:
            self.ledger_store.close()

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

    @property
    def has_tiers(self) -> bool:
        """Whether the models config maps any model tier (ADR 0023)."""
        return bool(self._tiers)

    def tier(self, name: str) -> str:
        """The `provider` or `provider/model` a model tier stands for (ADR 0023)."""
        try:
            return self._tiers[name]
        except KeyError:
            known = ", ".join(sorted(self._tiers)) or "none"
            raise ModelsConfigError(
                f"model tier {name[:40]!r} is not in the models config (tiers: {known})"
            ) from None

    def router(
        self,
        name: str,
        *,
        model: str | None = None,
        max_tokens: int | None = None,
        build: Callable[..., Any] | None = None,
    ) -> ModelRouter:
        """A per-station model router (ADR 0023) whose default is provider `name` (and
        `model`): what hosts give a live line. Adapters are built on first use."""
        return ModelRouter(self, name, model=model, max_tokens=max_tokens, build=build)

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
        from .adapters import build_adapter

        provider = self.provider(name)
        ledger = self.ledger(name)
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
