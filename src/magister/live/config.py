"""`magister.models.yaml`: which providers, keys (by env var), prices and caps (ADR 0007).

Pure Python + pydantic + PyYAML: importable without the `live` extra, so `magister models
list` works everywhere. Nothing here ever prints, logs or returns a key.
"""

from __future__ import annotations

import ipaddress
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

from ..errors import MagisterError
from .presets import PRESETS, Kind, TokensField

DEFAULT_FILE = "magister.models.yaml"
ENV_VAR = "MAGISTER_MODELS"
MAX_CONFIG_BYTES = 256_000
_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_PLACEHOLDER = re.compile(r"\$\{([A-Z][A-Z0-9_]{0,63})\}")
_PLACEHOLDER_VALUE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


class ModelsConfigError(MagisterError):
    """The models config is missing, unsafe or invalid."""


class Secret:
    """A key that never shows itself: `repr`, `str` and f-strings give `***`."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret('***')"

    def __str__(self) -> str:
        return "***"

    def __format__(self, spec: str) -> str:
        return "***"

    def __reduce__(self) -> Any:  # never pickled with its value
        raise TypeError("a Secret cannot be pickled")


class Price(BaseModel):
    """USD per 1 million tokens. Free tiers are 0."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    input: float = Field(ge=0, le=10_000)
    output: float = Field(ge=0, le=10_000)


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preset: str | None = None
    kind: Kind | None = None
    base_url: str | None = None
    api_key_env: str | None = None
    api_key: SecretStr | None = None  # inline key: only in a file nobody else can read
    model: str | None = Field(default=None, min_length=1, max_length=200)
    max_tokens: int = Field(default=1024, ge=1, le=200_000)
    max_tokens_field: TokensField | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    timeout_s: float = Field(default=60.0, gt=0, le=600)
    max_retries: int = Field(default=2, ge=0, le=5)
    max_retry_wait_s: float = Field(default=30.0, ge=0, le=300)
    max_response_bytes: int = Field(default=2_000_000, ge=1_000, le=50_000_000)
    budget_usd: float | None = Field(default=None, ge=0)
    assume_price: Price | None = None
    max_call_cost_usd: float = Field(default=0.05, gt=0, le=100)
    prices: dict[str, Price] = Field(default_factory=dict)
    requires_key: bool | None = None
    anthropic_version: str = Field(default="2023-06-01", pattern=r"^\d{4}-\d{2}-\d{2}$")


class ModelsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)

    @field_validator("providers", mode="before")
    @classmethod
    def _empty(cls, value: Any) -> Any:
        return {} if value is None else value  # every provider still commented out


@dataclass(frozen=True)
class ResolvedProvider:
    """A provider entry merged with its preset. `key` is None when not configured or not set."""

    name: str
    kind: Kind
    base_url: str  # may still contain ${NAME} placeholders; see `expanded_base_url`
    api_key_env: str | None
    model: str | None
    requires_key: bool
    max_tokens_field: TokensField
    config: ProviderConfig
    doc_url: str = ""
    key: Secret | None = field(default=None, repr=False)
    key_source: str = "none"  # "env", "inline" or "none"; never the value

    def price(self, model: str) -> Price | None:
        return self.config.prices.get(model)


def resolve_path(cli_value: str | os.PathLike[str] | None, env: Mapping[str, str]) -> Path:
    if cli_value:
        return Path(cli_value)
    if env.get(ENV_VAR):
        return Path(env[ENV_VAR])
    return Path(DEFAULT_FILE)


def _has_inline_key(raw: Any) -> bool:
    if not isinstance(raw, dict):
        return False
    providers = raw.get("providers")
    if not isinstance(providers, dict):
        return False
    return any(isinstance(p, dict) and p.get("api_key") for p in providers.values())


def load_models_config(path: str | os.PathLike[str]) -> ModelsConfig:
    """Read and validate the file. A file holding an inline key must not be readable by group
    or others (POSIX): otherwise this fails closed, naming the file and the fix, not the key."""
    p = Path(path)
    try:
        fd = os.open(p, os.O_RDONLY)
    except FileNotFoundError:
        raise ModelsConfigError(
            f"models config {p} not found (copy magister.models.example.yaml, see docs/models.md)"
        ) from None
    except OSError as exc:
        raise ModelsConfigError(f"cannot open models config {p}: {exc.strerror}") from None
    with os.fdopen(fd, "rb") as fh:
        info = os.fstat(fh.fileno())  # the mode of the file actually read (no race)
        if not stat.S_ISREG(info.st_mode):
            raise ModelsConfigError(f"models config {p} is not a regular file")
        data = fh.read(MAX_CONFIG_BYTES + 1)
    if len(data) > MAX_CONFIG_BYTES:
        raise ModelsConfigError(f"models config {p} is larger than {MAX_CONFIG_BYTES} bytes")
    try:
        raw = yaml.safe_load(data.decode("utf-8")) or {}
    except (UnicodeDecodeError, yaml.YAMLError):
        raise ModelsConfigError(f"models config {p} is not valid UTF-8 YAML") from None
    if _has_inline_key(raw) and os.name == "posix" and info.st_mode & 0o077:
        raise ModelsConfigError(
            f"models config {p} holds an inline api_key but is readable by group or others "
            f"(mode {stat.S_IMODE(info.st_mode):o}); run: chmod 600 {p}, or use api_key_env"
        )
    try:
        config = ModelsConfig.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(x) for x in first["loc"]) or "root"
        # The message never echoes input values (an inline key could be among them).
        raise ModelsConfigError(f"models config {p}: {where}: {first['msg']}") from None
    for name, entry in config.providers.items():
        _check_entry(name, entry)
    return config


def _check_entry(name: str, entry: ProviderConfig) -> None:
    if not _NAME.match(name):
        raise ModelsConfigError(f"invalid provider name {name[:40]!r}")
    preset_name = entry.preset or (name if name in PRESETS else None)
    if entry.preset is not None and entry.preset not in PRESETS:
        raise ModelsConfigError(f"provider {name}: unknown preset {entry.preset[:40]!r}")
    if preset_name is None and (entry.kind is None or entry.base_url is None):
        raise ModelsConfigError(f"provider {name}: give a preset, or both kind and base_url")
    if entry.api_key_env is not None and not _ENV_NAME.match(entry.api_key_env):
        raise ModelsConfigError(f"provider {name}: api_key_env must be an env var NAME")
    if entry.base_url is not None:
        check_base_url(entry.base_url, provider=name)


def check_base_url(url: str, *, provider: str) -> None:
    """HTTPS only, except plain HTTP to a loopback host (local models). No credentials,
    query or fragment in the URL."""
    probe = _PLACEHOLDER.sub("x", url)
    parts = urlsplit(probe)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ModelsConfigError(f"provider {provider}: base_url must be an http(s) URL")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ModelsConfigError(
            f"provider {provider}: base_url must not hold credentials, a query or a fragment"
        )
    if parts.scheme == "http" and not is_loopback(parts.hostname):
        raise ModelsConfigError(
            f"provider {provider}: plain http is only allowed to a loopback host; use https"
        )


def is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def resolve(config: ModelsConfig, env: Mapping[str, str]) -> dict[str, ResolvedProvider]:
    out: dict[str, ResolvedProvider] = {}
    for name, entry in config.providers.items():
        preset = PRESETS.get(entry.preset or name)
        kind = entry.kind or (preset.kind if preset else None)
        base_url = entry.base_url or (preset.base_url if preset else None)
        assert kind is not None and base_url is not None  # noqa: S101 (checked on load)
        key_env = entry.api_key_env or (preset.api_key_env if preset else None)
        requires_key = (
            entry.requires_key
            if entry.requires_key is not None
            else (preset.requires_key if preset else True)
        )
        key: Secret | None = None
        source = "none"
        if entry.api_key is not None and entry.api_key.get_secret_value().strip():
            key, source = Secret(entry.api_key.get_secret_value().strip()), "inline"
        elif key_env and env.get(key_env, "").strip():
            key, source = Secret(env[key_env].strip()), "env"
        out[name] = ResolvedProvider(
            name=name,
            kind=kind,
            base_url=base_url.rstrip("/"),
            api_key_env=key_env,
            model=entry.model or (preset.default_model if preset else None),
            requires_key=requires_key,
            max_tokens_field=entry.max_tokens_field
            or (preset.max_tokens_field if preset else "max_tokens"),
            config=entry,
            doc_url=preset.doc_url if preset else "",
            key=key,
            key_source=source,
        )
    return out


def expanded_base_url(provider: ResolvedProvider, env: Mapping[str, str]) -> str:
    """Fill `${NAME}` placeholders from the environment; values are restricted to
    `[A-Za-z0-9_-]` so they cannot change the host or path structure."""

    def fill(match: re.Match[str]) -> str:
        value = env.get(match.group(1), "").strip()
        if not value:
            raise ModelsConfigError(
                f"provider {provider.name}: environment variable {match.group(1)} is not set"
            )
        if not _PLACEHOLDER_VALUE.match(value):
            raise ModelsConfigError(
                f"provider {provider.name}: {match.group(1)} must be letters, digits, - or _"
            )
        return value

    url = _PLACEHOLDER.sub(fill, provider.base_url)
    check_base_url(url, provider=provider.name)
    return url
