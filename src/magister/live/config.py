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
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

from ..errors import MagisterError
from ..secrets import Secret as Secret  # re-exported: magister.live.Secret
from ..secrets import (
    SecretsError,
    SecretsProvider,
    build_secrets_provider,
)
from .presets import PRESETS, Kind, TokensField

DEFAULT_FILE = "magister.models.yaml"
ENV_VAR = "MAGISTER_MODELS"
MAX_CONFIG_BYTES = 256_000
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")  # always used with fullmatch
_ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
_PLACEHOLDER = re.compile(r"\$\{([A-Z][A-Z0-9_]{0,63})\}")
# Placeholders are for account ids in URL paths (Cloudflare), never for hosts or secrets.
_PLACEHOLDER_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,50}_ACCOUNT_ID")
_PLACEHOLDER_VALUE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_MODEL_NAME = re.compile(r"[\x21-\x7e]{1,200}")  # always used with fullmatch
_KEY_CHARS = re.compile(r"[\x21-\x7e]{8,4096}")  # printable ASCII, no spaces


class ModelsConfigError(MagisterError):
    """The models config is missing, unsafe or invalid."""


class Price(BaseModel):
    """USD per 1 million tokens. Free tiers are 0."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)
    input: float = Field(ge=0, le=10_000)
    output: float = Field(ge=0, le=10_000)


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    preset: str | None = None
    kind: Kind | None = None
    base_url: str | None = None
    api_key_env: str | None = None
    api_key: SecretStr | None = None  # inline key: only in a file nobody else can read
    model: str | None = Field(default=None, min_length=1, max_length=200)
    max_tokens: int = Field(default=1024, ge=1, le=200_000)
    # The most output tokens each model may be asked for (ADR 0023): a station's max_tokens
    # above it is refused when its adapter is built, before any run.
    max_output_tokens: dict[str, Annotated[int, Field(ge=1, le=200_000)]] = Field(
        default_factory=dict
    )
    max_tokens_field: TokensField | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    timeout_s: float = Field(default=60.0, gt=0, le=600)
    max_retries: int = Field(default=2, ge=0, le=5)
    max_retry_wait_s: float = Field(default=30.0, ge=0, le=300)
    deadline_s: float = Field(default=180.0, gt=0, le=3600)  # whole call, retries included
    max_response_bytes: int = Field(default=2_000_000, ge=1_000, le=50_000_000)
    budget_usd: float | None = Field(default=None, ge=0)
    assume_price: Price | None = None
    max_call_cost_usd: float = Field(default=0.05, gt=0, le=100)
    prices: dict[str, Price] = Field(default_factory=dict)
    requires_key: bool | None = None
    anthropic_version: str = Field(default="2023-06-01", pattern=r"^\d{4}-\d{2}-\d{2}$")


class SecretsConfig(BaseModel):
    """Where `api_key_env` names are looked up (ADR 0021). Default: environment variables.
    `provider: file` reads `<dir>/<NAME>` instead (a relative `dir` is relative to this
    file); see docs/security/identity-and-secrets.md."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: Literal["env", "file"] = "env"
    dir: Path | None = None
    # file only: accept a folder whose permissions cannot be checked (Windows). Off by
    # default: such a folder is refused (ADR 0021, decision B).
    allow_unchecked_permissions: bool = False


class ModelsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    # Model tiers a line can name per station (ADR 0023): tier -> "provider" (its default
    # model) or "provider/model". The line says `model: small`; this file says what small is.
    tiers: dict[str, str] = Field(default_factory=dict)
    secrets: SecretsConfig = Field(default_factory=SecretsConfig)

    @field_validator("providers", "tiers", mode="before")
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
    # "env" or "file" (the secrets provider), "inline", "invalid" or "none"; never the value
    key_source: str = "none"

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
    """Read and validate the file. A file holding an inline key must belong to the current
    user, not be readable or writable by group or others, and sit in a folder others cannot
    write to (POSIX): otherwise this fails closed, naming the file and the fix, never the key."""
    p = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)  # a FIFO cannot block the open
    try:
        fd = os.open(p, flags)
    except FileNotFoundError:
        raise ModelsConfigError(
            f"models config {p} not found (copy magister.models.example.yaml, see docs/models.md)"
        ) from None
    except OSError as exc:
        raise ModelsConfigError(f"cannot open models config {p}: {exc.strerror}") from None
    try:
        info = os.fstat(fd)  # the file actually opened (no race with a rename)
        if not stat.S_ISREG(info.st_mode):
            raise ModelsConfigError(f"models config {p} is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            data = fh.read(MAX_CONFIG_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_CONFIG_BYTES:
        raise ModelsConfigError(f"models config {p} is larger than {MAX_CONFIG_BYTES} bytes")
    try:
        raw = yaml.safe_load(data.decode("utf-8")) or {}
    except (UnicodeDecodeError, yaml.YAMLError, RecursionError):
        raise ModelsConfigError(f"models config {p} is not valid UTF-8 YAML") from None
    if _has_inline_key(raw):
        _check_private(p, info)
    try:
        config = ModelsConfig.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        # Only known field names and valid provider names are echoed: a key pasted in the
        # wrong place (as a field or provider name) must not end up in an error message.
        where = ".".join(_loc_part(x) for x in first["loc"]) or "root"
        raise ModelsConfigError(f"models config {p}: {where}: {first['msg']}") from None
    except RecursionError:
        raise ModelsConfigError(f"models config {p}: nested too deeply") from None
    for name, entry in config.providers.items():
        _check_entry(name, entry)
    for tier, target in config.tiers.items():
        _check_tier(tier, target, config)
    if config.secrets.dir is not None and not config.secrets.dir.is_absolute():
        secrets = config.secrets.model_copy(update={"dir": p.resolve().parent / config.secrets.dir})
        config = config.model_copy(update={"secrets": secrets})
    return config


def split_model_ref(ref: str) -> tuple[str, str | None]:
    """`provider/model` -> (provider, model); `provider` -> (provider, None). The model part
    may itself contain `/` (`openrouter/meta/llama`): only the first one splits."""
    provider, _, model = ref.partition("/")
    return provider, (model or None)


def _check_tier(tier: str, target: str, config: ModelsConfig) -> None:
    if not _NAME.fullmatch(tier):
        raise ModelsConfigError(
            "invalid tier name (use 1 to 32 of a-z, 0-9, - and _, starting with a letter)"
        )
    provider, model = split_model_ref(target)
    if provider not in config.providers:
        raise ModelsConfigError(
            f"tier {tier}: its target must be a configured provider, or provider/model"
        )
    if model is not None and not _MODEL_NAME.fullmatch(model):
        raise ModelsConfigError(f"tier {tier}: the model name must be printable ASCII")


_KNOWN_FIELDS = (
    set(ModelsConfig.model_fields)
    | set(ProviderConfig.model_fields)
    | set(Price.model_fields)
    | set(SecretsConfig.model_fields)
)


def secrets_provider(config: ModelsConfig, env: Mapping[str, str]) -> SecretsProvider:
    """The secrets provider the config selects (environment variables by default)."""
    try:
        return build_secrets_provider(
            config.secrets.provider,
            directory=config.secrets.dir,
            environ=env,
            allow_unchecked=config.secrets.allow_unchecked_permissions,
        )
    except SecretsError as exc:
        raise ModelsConfigError(str(exc)) from None


def _loc_part(part: Any) -> str:
    text = str(part)
    if isinstance(part, int) or text in _KNOWN_FIELDS or _NAME.fullmatch(text):
        return text
    return "<?>"


def _check_private(p: Path, info: os.stat_result) -> None:
    if os.name != "posix":
        return
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        raise ModelsConfigError(
            f"models config {p} holds an inline api_key but is accessible by group or others "
            f"(mode {mode:o}); run: chmod 600 {p}, or use api_key_env"
        )
    if info.st_uid != os.geteuid():
        raise ModelsConfigError(
            f"models config {p} holds an inline api_key but belongs to another user; "
            "use your own copy, or api_key_env"
        )
    try:
        parent = os.stat(p.resolve().parent)
    except OSError:
        raise ModelsConfigError(f"cannot check the folder of models config {p}") from None
    if parent.st_mode & 0o022 and not parent.st_mode & stat.S_ISVTX:
        raise ModelsConfigError(
            f"models config {p} holds an inline api_key in a folder others can write to "
            "(they could replace the file); move it, or use api_key_env"
        )


def _check_entry(name: str, entry: ProviderConfig) -> None:
    if not _NAME.fullmatch(name):
        raise ModelsConfigError(
            "invalid provider name (use 1 to 32 of a-z, 0-9, - and _, starting with a letter)"
        )
    if name == "simulated":  # reserved for the simulator: real spend must never look simulated
        raise ModelsConfigError("the provider name 'simulated' is reserved for the simulator")
    preset_name = entry.preset or (name if name in PRESETS else None)
    if entry.preset is not None and entry.preset not in PRESETS:
        raise ModelsConfigError(
            f"provider {name}: unknown preset (known: {', '.join(sorted(PRESETS))})"
        )
    if preset_name is None and (entry.kind is None or entry.base_url is None):
        raise ModelsConfigError(f"provider {name}: give a preset, or both kind and base_url")
    if entry.api_key_env is not None and not _ENV_NAME.fullmatch(entry.api_key_env):
        raise ModelsConfigError(f"provider {name}: api_key_env must be an env var NAME")
    if entry.base_url is not None:
        check_base_url(entry.base_url, provider=name)


def check_base_url(url: str, *, provider: str) -> None:
    """HTTPS only, except plain HTTP to a loopback host (local models). No credentials,
    query or fragment in the URL. `${NAME_ACCOUNT_ID}` placeholders only in the path. When
    httpx is installed, the URL is also parsed the way it will be sent, and both parsers must
    agree on scheme, host and port."""
    if any(ch.isspace() or not ch.isprintable() or ord(ch) > 0x7E for ch in url):
        raise ModelsConfigError(f"provider {provider}: base_url must be plain printable ASCII")
    for match in _PLACEHOLDER.finditer(url):
        if not _PLACEHOLDER_NAME.fullmatch(match.group(1)):
            raise ModelsConfigError(
                f"provider {provider}: only ${{..._ACCOUNT_ID}} placeholders are allowed"
            )
    probe = _PLACEHOLDER.sub("x", url)
    if "$" in probe or "\\" in probe:
        raise ModelsConfigError(f"provider {provider}: base_url has a malformed placeholder")
    parts = urlsplit(probe)
    if _PLACEHOLDER.search(urlsplit(url).netloc):
        raise ModelsConfigError(f"provider {provider}: placeholders are not allowed in the host")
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
    try:
        port = parts.port
    except ValueError:
        raise ModelsConfigError(f"provider {provider}: base_url has an invalid port") from None
    try:
        import httpx  # type: ignore[import-not-found,unused-ignore]
    except ImportError:
        return
    try:
        sent = httpx.URL(probe)
    except Exception:  # httpx.InvalidURL and friends
        raise ModelsConfigError(f"provider {provider}: invalid base_url") from None
    if (sent.scheme, (sent.host or "").lower(), sent.port) != (
        parts.scheme,
        parts.hostname.lower(),
        port,
    ):
        raise ModelsConfigError(f"provider {provider}: base_url is ambiguous; write it plainly")


def is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def resolve(
    config: ModelsConfig,
    env: Mapping[str, str],
    secrets: SecretsProvider | None = None,
) -> dict[str, ResolvedProvider]:
    """Merge entries with presets and look keys up. `secrets` defaults to the provider the
    config selects; the key named by `api_key_env` comes only from there."""
    if secrets is None:
        secrets = secrets_provider(config, env)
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
        raw_key = ""
        if entry.api_key is not None and entry.api_key.get_secret_value().strip():
            raw_key, source = entry.api_key.get_secret_value().strip(), "inline"
        elif key_env:
            try:
                found = secrets.get(key_env)
            except SecretsError as exc:
                raise ModelsConfigError(f"provider {name}: {exc}") from None
            if found is not None:
                raw_key, source = found.reveal(), secrets.name
        if raw_key:
            if _KEY_CHARS.fullmatch(raw_key):
                key = Secret(raw_key)
            else:  # pasted quotes, zero-width spaces, line breaks: refused, never echoed
                source = "invalid"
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
        if not _PLACEHOLDER_VALUE.fullmatch(value):
            raise ModelsConfigError(
                f"provider {provider.name}: {match.group(1)} must be letters, digits, - or _"
            )
        return value

    check_base_url(provider.base_url, provider=provider.name)  # the template: placeholder rules
    url = _PLACEHOLDER.sub(fill, provider.base_url)
    check_base_url(url, provider=provider.name)
    return url
