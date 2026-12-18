"""One adapter per model choice of a line's stations (ADR 0023).

A `ModelRouter` is what a host hands to a live line instead of a single adapter. It is an
adapter itself (the host's default provider and model, for every station that names nothing),
and it builds, on first use and once per choice, the adapter of each station that names a
model tier, a `provider/model` or a `max_tokens`. Every adapter comes from the same
`ModelRegistry`, so all adapters of one provider share that provider's spend ledger and cap.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from ..line import AI_KINDS, LineDef
from ..llm import LLMAdapter, LLMResponse
from .config import ModelsConfigError, split_model_ref

if TYPE_CHECKING:
    from . import ModelRegistry

log = logging.getLogger("magister.live")

# Cost tiers the packs ship: in a models file without `tiers:` they run on the host's model.
FALLBACK_TIERS = frozenset({"small", "large", "default"})

Target = tuple[str, str | None, int | None]  # provider, model (None: its default), max_tokens


class ModelRouter:
    """The host's default model plus, lazily, one adapter per (provider, model, max_tokens)."""

    def __init__(
        self,
        registry: ModelRegistry,
        provider: str,
        *,
        model: str | None = None,
        max_tokens: int | None = None,
        build: Callable[..., Any] | None = None,
    ) -> None:
        self._registry = registry
        self.provider = provider
        self._model = model
        self._max_tokens = max_tokens
        self._build = build or registry.adapter
        self._adapters: dict[Target, Any] = {}
        self._untiered: set[str] = set()
        # The default adapter is built now, so a missing key or model fails before any run
        # (as a single adapter did); the stations' own adapters are built on first use.
        self._adapter((provider, model, max_tokens))

    def __repr__(self) -> str:
        return f"ModelRouter(provider={self.provider!r}, model={self._model!r})"

    # ------------------------------------------------------------------ routing
    def resolve(self, model: str | None) -> tuple[str, str | None]:
        """A line's model reference -> (provider, model). None: the router's default.
        A bare name is a tier of the models config; `provider/model` names both."""
        if model is None:
            return self.provider, self._model
        if "/" not in model:
            if not self._registry.has_tiers:
                # A models file written before ADR 0023 maps no tier. Only the cost tiers the
                # packs ship fall back to the host's model (Architect decision A): a tier that
                # may say *where* a model runs (local, eu, private) never silently runs
                # elsewhere. Once the file has `tiers:`, every tier a line names must be in it.
                if model not in FALLBACK_TIERS:
                    raise ModelsConfigError(
                        f"model tier {model[:40]!r} is not mapped: the models config has no "
                        "tiers section, and only the cost tiers "
                        f"{', '.join(sorted(FALLBACK_TIERS))} fall back to the host's model; "
                        f"add tiers: {{{model[:40]}: provider/model}} to the models config"
                    )
                if model not in self._untiered:
                    self._untiered.add(model)
                    log.warning(
                        "model tier %s: the models config has no tiers section; using the "
                        "default model of provider %s (add tiers: to choose one)",
                        model[:40],
                        self.provider,
                    )
                return self.provider, self._model
            target = self._registry.tier(model)
            return split_model_ref(target)
        provider, name = split_model_ref(model)
        self._registry.provider(provider)
        return provider, name

    def routed(self, *, model: str | None, max_tokens: int | None) -> Any:
        provider, name = self.resolve(model)
        # A station that names only max_tokens keeps the host's model; one that names a
        # model gets that provider's configured limit unless it names its own.
        limit = max_tokens if max_tokens is not None or model is not None else self._max_tokens
        return self._adapter((provider, name, limit))

    def check_line(self, line: LineDef) -> None:
        """Every model the line's AI stations name must resolve: refused before any run."""
        for st in line.stations:
            if st.kind in AI_KINDS:
                model, _ = line.station_model(st.id)
                try:
                    self.resolve(model)
                except ModelsConfigError as exc:
                    raise ModelsConfigError(
                        f"line '{line.name}', station '{st.id}': {exc}"
                    ) from None

    def _adapter(self, target: Target) -> Any:
        found = self._adapters.get(target)
        if found is None:
            provider, model, max_tokens = target
            found = self._build(provider, model=model, max_tokens=max_tokens)
            self._adapters[target] = found
        return found

    @property
    def default(self) -> Any:
        return self._adapter((self.provider, self._model, self._max_tokens))

    @property
    def model(self) -> str:
        return str(getattr(self.default, "model", "") or "")

    # ------------------------------------------------ the default adapter's protocol
    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        adapter: LLMAdapter = self.default
        return adapter.complete(system=system, prompt=prompt, station_id=station_id)

    def complete_bounded(
        self, *, system: str, prompt: str, station_id: str, max_cost_usd: float | None
    ) -> LLMResponse:
        response: LLMResponse = self.default.complete_bounded(
            system=system, prompt=prompt, station_id=station_id, max_cost_usd=max_cost_usd
        )
        return response

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
        return self.default.estimate_max_cost_usd(system=system, prompt=prompt)  # type: ignore[no-any-return]

    def remaining_budget_usd(self) -> float | None:
        return self.default.remaining_budget_usd()  # type: ignore[no-any-return]

    def close(self) -> None:
        for adapter in self._adapters.values():
            if hasattr(adapter, "close"):
                adapter.close()
