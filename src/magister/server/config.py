"""Server configuration, token digests and bind checks. No web dependency here.

Tokens never appear in the configuration: only their SHA-256 hex digests. Tokens are expected
to be long random strings (`magister serve --hash-token` makes one), which is why an unsalted
digest is enough: it protects the file, not a guessable password.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import re
import stat
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    StrictBool,
    StrictFloat,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)

from ..connectors.config import ConnectorConfig, check_names
from ..hooks import HookConfigError, HooksConfig, check_link_base
from ..principals import Principal, PrincipalKind, Role
from .identity_config import IdentityConfig

MIN_TOKEN_CHARS = 32
MAX_TOKEN_CHARS = 512
MIN_KEY_BYTES = 32
KEY_ENV = "MAGISTER_AUDIT_KEY"
LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})


class ConfigError(Exception):
    """The configuration is missing, invalid or unsafe. The message never contains secrets."""


def hash_token(token: str) -> str:
    """SHA-256 hex digest of a token, as stored in the configuration."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def constant_time_equals(a: str, b: str) -> bool:
    """Compare two strings without leaking where they differ."""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


class PrincipalConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._@-]*$")
    kind: Literal["human", "agent", "system"] = "human"
    role: Role | None = None
    token_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _role_matches_kind(self) -> PrincipalConfig:
        if self.kind == "human" and self.role is None:
            raise ValueError(f"human '{self.id}' needs a role")
        if self.kind != "human" and self.role is not None:
            raise ValueError(f"only humans can hold a role ('{self.id}')")
        return self

    def principal(self) -> Principal:
        return Principal(self.id, PrincipalKind(self.kind), self.role)


LINE_KEY = r"^[a-z][a-z0-9_]{0,40}$"
PROVIDER_NAME = r"^[a-z][a-z0-9_-]{0,31}$"


class LiveLineConfig(BaseModel):
    """Explicit opt-in of one line to a real model (ADR 0010). The provider is a name from
    the models config (`magister.models.yaml`); its key, prices and cap stay there."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    provider: str = Field(pattern=PROVIDER_NAME)
    model: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"^[!-~]+$")
    # Replaces the line's own run budget for runs started here (positive, finite). Strict:
    # a number, not a string or a boolean.
    budget_usd: (
        Annotated[StrictFloat | StrictInt, Field(gt=0, le=1_000_000, allow_inf_nan=False)] | None
    ) = None
    # Without budget_usd the run budget is the line's worst case with this model (logged at
    # startup). A budget_usd below it is refused unless this is true: the run may then stop
    # at the Andon before it ends.
    allow_low_budget: StrictBool = False
    # ADR 0026, decision 3: send files a person uploads to this real model. Off by default; each
    # run also needs confirm_live_inputs: true.
    accept_live_inputs: StrictBool = False


class LineFileConfig(BaseModel):
    """A line from a YAML file, with no pack (ADR 0028). Paths are relative to the config."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    file: Path
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    # A Python file defining HANDLERS (side-effect tools and other code): the same trust as
    # installing a pack. Never named by the line YAML itself.
    handlers: Path | None = None
    # Scripted answers for the simulated variant; without one, generic answers (ADR 0028, 6).
    answers: Path | None = None
    # The initial data every run of this line starts with.
    initial: dict[str, Any] = Field(default_factory=dict)


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    principals: tuple[PrincipalConfig, ...] = Field(min_length=1)
    audit_key_file: Path | None = None
    db: Path | None = None
    workspace_dir: Path | None = None
    public_origin: str | None = None  # e.g. https://magister.example.org (the TLS proxy)
    cookie_secure: bool | None = None  # default: Secure whenever the page is served over HTTPS
    session_idle_minutes: int = Field(default=60, ge=1, le=24 * 60)
    session_max_hours: int = Field(default=12, ge=1, le=7 * 24)
    max_body_bytes: int = Field(default=256 * 1024, ge=1024, le=16 * 1024 * 1024)
    # ADR 0026: the largest replacement one gate edit may carry (each value), so an edit
    # cannot exceed the size a line's worst case assumed.
    max_edit_bytes: int = Field(default=64 * 1024, ge=1024, le=1024 * 1024)
    # ADR 0026, decision 2: the isolated reader of an xlsx, docx or pdf is killed after this.
    extraction_timeout_s: float = Field(default=20.0, ge=1.0, le=120.0)
    auth_failure_limit: int = Field(default=10, ge=1, le=1000)
    auth_failure_window_seconds: int = Field(default=300, ge=10, le=24 * 3600)
    lines: tuple[str, ...] | None = None  # allow-list of line names; default: every installed
    # ADR 0028: lines from YAML files, hosted next to the installed packs' lines.
    line_files: tuple[LineFileConfig, ...] = ()
    max_active_runs: int = Field(default=50, ge=1, le=10_000)
    max_active_runs_per_principal: int = Field(default=10, ge=1, le=10_000)
    # Demo pacing, only with `magister serve --demo`: each simulated model call really waits
    # this long, so people see stations (three reviewers at once) work. 0 (default): no wait.
    # Audit records and chains do not change (SimClock); only the wall clock does.
    demo_pace_ms: int = Field(default=0, ge=0, le=10_000)
    # Live lines (ADR 0010): off unless listed here. Line key -> provider (and model, budget).
    live_lines: dict[str, LiveLineConfig] | None = None
    # The models config those providers come from (default: $MAGISTER_MODELS or
    # ./magister.models.yaml); read only when live_lines is set.
    models_config: Path | None = None
    # Save live run state in the database and restore it at start (ADR 0013). Needs an
    # explicit workspace_dir, so restored runs find their files.
    persist_runs: bool = False
    # Who is making a request (ADR 0021). Default: bearer token digests, as above.
    identity: IdentityConfig = Field(default_factory=IdentityConfig)
    # Observer hooks (ADR 0029): signed webhooks with ids and a link only. Absent: none.
    hooks: HooksConfig | None = None
    # Where approved results may be saved, and by which lines (ADR 0031). Absent: nowhere.
    connectors: dict[str, ConnectorConfig] = Field(default_factory=dict, max_length=20)
    # The file this config was read from: no connector folder may contain it.
    _source: Path | None = PrivateAttr(default=None)

    @field_validator("public_origin")
    @classmethod
    def _origin(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = urlsplit(value)
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise ValueError("public_origin must be an origin such as https://host[:port]")
        if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username:
            raise ValueError("public_origin must be an origin only (no path, query or user)")
        return f"{parts.scheme}://{parts.netloc}".lower()

    @model_validator(mode="after")
    def _unique(self) -> ServerConfig:
        ids = [p.id.strip().casefold() for p in self.principals]
        if len(set(ids)) != len(ids):
            raise ValueError("principal ids must be unique (case-insensitive)")
        digests = [p.token_sha256 for p in self.principals]
        if len(set(digests)) != len(digests):
            raise ValueError("two principals share the same token digest")
        if self.persist_runs and self.workspace_dir is None:
            raise ValueError(
                "persist_runs needs workspace_dir (a temporary folder is new in each process)"
            )
        check_names(self.connectors)
        for key in self.live_lines or {}:
            if not re.fullmatch(LINE_KEY, key):
                raise ValueError("live_lines: line names are 1 to 41 of a-z, 0-9 and _")
        if self.remote:  # served to other machines through a proxy: HTTPS only
            if not (self.public_origin or "").startswith("https://"):
                raise ValueError("a public_origin that is not loopback must use https://")
            if self.cookie_secure is False:
                raise ValueError("cookie_secure: false is refused with a non-loopback origin")
        if self.hooks is not None and self.hooks.link_base is None and self.public_origin:
            try:  # the default link base must pass the link_base rule (ADR 0029, decision 4)
                check_link_base(
                    self.public_origin, allow_private=self.hooks.allow_private_addresses
                )
            except HookConfigError as exc:
                raise ValueError(f"hooks: public_origin used as link_base: {exc}") from None
        return self

    @property
    def remote(self) -> bool:
        """Remote mode: the configured public origin is reachable from other machines.
        HSTS, Secure cookies and trusted proxy headers are on, whatever the bind address."""
        host = urlsplit(self.public_origin).hostname if self.public_origin else None
        return host is not None and not is_loopback(host)

    def protected_paths(self) -> list[Path]:
        """What a connector folder may not be, contain or be inside of (ADR 0031): the
        workspace, and every file or folder of settings, code, keys and records named here."""
        found: list[Path | None] = [
            self._source,
            self.audit_key_file,
            self.db,
            self.workspace_dir,
            self.models_config or Path(os.environ.get("MAGISTER_MODELS", "magister.models.yaml")),
        ]
        for entry in self.line_files:
            found += [entry.file, entry.handlers, entry.answers]
        if self.hooks is not None and self.hooks.secrets.dir is not None:
            found.append(Path(self.hooks.secrets.dir))
        return [p for p in found if p is not None]

    def principal_list(self) -> list[Principal]:
        return [p.principal() for p in self.principals]


def load_config(path: str | Path) -> ServerConfig:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc.strerror}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"config {path} is not valid YAML") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"config {path} must be a YAML mapping")
    try:
        config = ServerConfig.model_validate(data)
    except ValidationError as exc:
        # Only locations and messages: never the input values.
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or 'config'}: {err['msg']}"
            for err in exc.errors()
        )
        raise ConfigError(f"invalid config {path}: {problems}") from exc
    base = Path(path).resolve().parent
    if config.audit_key_file is not None and not config.audit_key_file.is_absolute():
        config = config.model_copy(update={"audit_key_file": base / config.audit_key_file})
    if config.models_config is not None and not config.models_config.is_absolute():
        config = config.model_copy(update={"models_config": base / config.models_config})
    if config.line_files:
        config = config.model_copy(
            update={"line_files": tuple(_relative_to(base, e) for e in config.line_files)}
        )
    config._source = Path(path).resolve()
    return config


def _relative_to(base: Path, entry: LineFileConfig) -> LineFileConfig:
    update: dict[str, Path] = {}
    for key in ("file", "handlers", "answers"):
        value = getattr(entry, key)
        if value is not None and not value.is_absolute():
            update[key] = base / value
    return entry.model_copy(update=update)


class TokenDirectory:
    """Maps presented tokens to principals by digest, comparing with every entry."""

    def __init__(self, entries: Sequence[PrincipalConfig]) -> None:
        self._entries = [(e.token_sha256, e.principal()) for e in entries]

    def lookup(self, token: str) -> Principal | None:
        if not token or len(token) > MAX_TOKEN_CHARS:
            return None
        digest = hash_token(token)
        found: Principal | None = None
        for stored, principal in self._entries:  # no early exit: same work for every token
            if constant_time_equals(digest, stored):
                found = principal
        return found


def load_audit_key(config: ServerConfig, environ: Mapping[str, str] | None = None) -> bytes:
    """The HMAC key of the audit chain, from the environment or a key file (not both)."""
    env = os.environ if environ is None else environ
    from_env = env.get(KEY_ENV)
    if from_env is not None and config.audit_key_file is not None:
        raise ConfigError(f"set either {KEY_ENV} or audit_key_file, not both")
    if from_env is not None:
        key = from_env.strip().encode("utf-8")
    elif config.audit_key_file is not None:
        key_path = config.audit_key_file
        try:
            info = key_path.stat()
        except OSError as exc:
            raise ConfigError(f"cannot read audit key file {key_path}: {exc.strerror}") from exc
        if os.name == "posix" and info.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise ConfigError(
                f"audit key file {key_path} is accessible by group or others; chmod 600 it"
            )
        key = key_path.read_bytes().strip()
    else:
        raise ConfigError(
            f"no audit key: set {KEY_ENV} or audit_key_file (at least {MIN_KEY_BYTES} bytes)"
        )
    if len(key) < MIN_KEY_BYTES:
        raise ConfigError(f"the audit key must be at least {MIN_KEY_BYTES} bytes long")
    return key


def is_loopback(host: str) -> bool:
    """True only for names and addresses that cannot be reached from another machine."""
    name = host.strip().strip("[]").lower()
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def check_bind(host: str, *, allow_remote: bool, config: ServerConfig) -> None:
    """Refuse a non-loopback bind unless explicitly allowed behind a TLS-terminating proxy."""
    if is_loopback(host):
        return
    if not allow_remote:
        raise ConfigError(
            f"refusing to bind {host!r}: it is reachable from other machines. Bind 127.0.0.1 "
            "and put a TLS-terminating reverse proxy in front, then pass --allow-remote "
            "(see docs/control-room.md)"
        )
    if not config.remote:
        raise ConfigError(
            "--allow-remote needs public_origin: https://... in the config (the non-loopback "
            "address of the TLS-terminating proxy in front of the server)"
        )
    if config.cookie_secure is False:
        raise ConfigError("--allow-remote cannot be used with cookie_secure: false")
