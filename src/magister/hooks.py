"""Observer hooks (ADR 0029): signed webhooks that tell people a gate waits for them.

Hooks only observe. They are offered an audit record after it is stored (`ObservedAuditStore`),
send a fixed payload of ids and a link (never run content) on worker threads, and record every
delivery in the engine's control chain (`hook.delivered`, `hook.failed`, `hook.dropped`). Nothing
a hook does or answers reaches the engine: a run never waits for, depends on, or fails because
of a hook. Hooks are configured by the host only (the server config, or Python), never by a line.

Order of use (ADR 0029, decision 6):

    dispatcher = HookDispatcher(hooks, allowed_hosts={...}, link_base="https://...")
    engine = Engine(handlers, audit_store=observe(store, dispatcher), audit_key=key)
    engine.restore(rebind)          # optional; before bind
    dispatcher.bind(engine)         # starts the workers
    dispatcher.renotify_pending(engine.runs())
    ...
    dispatcher.close(timeout=10)

Until `bind`, offered events are only buffered: no delivery record can be written while restore
may still replace the control chain.
"""

from __future__ import annotations

import base64
import collections
import concurrent.futures
import hashlib
import hmac
import http.client
import ipaddress
import json
import logging
import random
import re
import socket
import ssl
import threading
import time
import uuid
import weakref
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from opentelemetry.metrics import Observation
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import __version__, telemetry
from .audit import AuditRecord, AuditStore
from .secrets import Secret, SecretsProvider

if TYPE_CHECKING:  # pragma: no cover
    from .engine import Engine, Run

log = logging.getLogger("magister.hooks")

# --------------------------------------------------------------------------- events
# Hook event -> the audit record type it comes from (decision 3). Nothing else is hookable.
HOOK_EVENTS = ("gate.requested", "andon.pulled", "run.halted", "run.failed", "run.completed")
_RECORD_TYPES = frozenset(
    {"gate.requested", "andon.pulled", "andon.released", "run.halted", "run.ended", "run.completed"}
)
CONTROL_PREFIX = "control-"

# Id patterns (decision 4, review B1). A value that does not match is sent as null.
RUN_ID_RE = re.compile(r"^(?:[a-z][a-z0-9_]{0,40}-[0-9a-f]{12}|run-[0-9a-f]{12})$")
REQUEST_RE = re.compile(r"^(?:[a-z][a-z0-9_]{0,40}-[0-9a-f]{12}|run-[0-9a-f]{12}):gate:[0-9]{1,6}$")
CONTROL_RE = re.compile(r"^control-[0-9a-f]{12}$")
GATE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
LINE_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
LINE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
LINE_TITLE_RE = re.compile(r"^[\w .,:()&'/-]{1,80}$")
HOOK_NAME_RE = re.compile(r"^[a-z0-9_-]{1,64}$")
_LINK_PATH_RE = re.compile(r"^[A-Za-z0-9/._-]{0,200}$")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")

SCHEMA = "magister.hook/1"
MAX_BODY = 4096
MAX_RESPONSE = 1024
MIN_KEY_BYTES = 24
MAX_HOOKS = 20
_BACKOFF = (1.0, 4.0, 16.0, 30.0)
_INDEX_RUNS = 10_000


class HookConfigError(ValueError):
    """A hook configuration that cannot be used. The message never contains a secret."""


def _match(pattern: re.Pattern[str], value: Any) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


# --------------------------------------------------------------------------- addresses
def normalise_host(host: str) -> str:
    """Lower case, one trailing dot removed, IDNA (punycode) form. Raises on a bad name."""
    name = host.strip().lower()
    if name.endswith("."):
        name = name[:-1]
    if not name or ".." in name:
        raise HookConfigError("empty or malformed host name")
    try:
        ascii_name = name.encode("idna").decode("ascii")
    except UnicodeError:
        raise HookConfigError("host name cannot be converted to IDNA") from None
    return ascii_name


def is_ip_literal(host: str) -> bool:
    """True for anything a resolver may read as an address: IPv4 and IPv6 literals, and forms
    such as `0x7f.1` or a bare integer that `inet_aton` accepts."""
    bare = host.strip("[]")
    try:
        ipaddress.ip_address(bare)
        return True
    except ValueError:
        pass
    if "%" in bare or ":" in bare:
        return True
    try:
        socket.inet_aton(bare)
        return True
    except OSError:
        pass
    return all(re.fullmatch(r"0x[0-9a-f]*|[0-9]+", label) for label in bare.split("."))


def _embedded_v4(addr: ipaddress.IPv6Address) -> list[ipaddress.IPv4Address]:
    """IPv4 addresses an IPv6 address carries: mapped, compatible, 6to4, Teredo, NAT64."""
    out: list[ipaddress.IPv4Address] = []
    if addr.ipv4_mapped is not None:
        out.append(addr.ipv4_mapped)
    if addr.sixtofour is not None:
        out.append(addr.sixtofour)
    if addr.teredo is not None:
        out.extend(addr.teredo)
    value = int(addr)
    if value >> 32 == 0 and value > 1:  # ::/96 IPv4-compatible (not :: or ::1)
        out.append(ipaddress.IPv4Address(value & 0xFFFFFFFF))
    if addr in ipaddress.IPv6Network("64:ff9b::/96"):
        out.append(ipaddress.IPv4Address(value & 0xFFFFFFFF))
    return out


def address_allowed(address: str, *, allow_private: bool = False) -> bool:
    """The rule of decision 10: global only (an allow rule), after unwrapping embedded IPv4."""
    if allow_private:
        return True
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if not _public(ip):
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in ipaddress.IPv6Network("64:ff9b:1::/48"):  # local-use NAT64 (RFC 8215)
            return False
        return all(_public(v4) for v4 in _embedded_v4(ip))
    return True


def _public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """`is_global`, and none of the ranges some Python versions still call global
    (multicast in particular)."""
    return ip.is_global and not (
        ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_private
        or (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local)
    )


@dataclass(frozen=True)
class Target:
    """A checked destination: scheme, normalised host, port and path (with query)."""

    scheme: str
    host: str
    port: int
    path: str

    @property
    def allow_key(self) -> str:
        """The allow-list entry this target needs: the bare host only for the scheme's own
        port (443 for https, 80 for http), `host:port` for anything else (review N-b)."""
        default = 443 if self.scheme == "https" else 80
        return self.host if self.port == default else f"{self.host}:{self.port}"


def check_url(url: str, *, allowed_hosts: frozenset[str], allow_private: bool = False) -> Target:
    """Every static check of decision 10. Raises `HookConfigError` (never naming the URL)."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:  # e.g. an unclosed IPv6 bracket
        raise HookConfigError("the URL cannot be parsed") from None
    scheme = parts.scheme.lower()
    if scheme == "http" and not allow_private:
        raise HookConfigError("http is allowed only with allow_private_addresses (local tests)")
    if scheme not in ("https", "http"):
        raise HookConfigError("the URL must be https")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise HookConfigError("the URL must not carry user info")
    if parts.fragment:
        raise HookConfigError("the URL must not have a fragment")
    raw_host = parts.hostname or ""
    if "%" in parts.netloc:
        raise HookConfigError("the URL must not carry an IPv6 zone id")
    literal = is_ip_literal(raw_host)
    if literal and not allow_private:
        raise HookConfigError("the URL host must be a name, not an IP address")
    try:
        port = parts.port
    except ValueError:
        raise HookConfigError("the URL port is invalid") from None
    host = raw_host if literal else normalise_host(raw_host)
    default = 443 if scheme == "https" else 80
    target = Target(
        scheme,
        host,
        port or default,
        (parts.path or "/") + (f"?{parts.query}" if parts.query else ""),
    )
    if target.allow_key not in allowed_hosts:
        raise HookConfigError("the URL host (and port) is not in allowed_hosts")
    return target


# --------------------------------------------------------------------------- signing
def decode_key(secret: str) -> bytes:
    """A Standard Webhooks secret, `whsec_<base64>`, to its HMAC key bytes (decision 9)."""
    if not secret.startswith("whsec_"):
        raise HookConfigError("the secret must be in the form whsec_<base64>")
    try:
        key = base64.b64decode(secret[len("whsec_") :], validate=True)
    except ValueError:
        raise HookConfigError("the secret is not valid base64 after whsec_") from None
    if len(key) < MIN_KEY_BYTES:
        raise HookConfigError(f"the secret must decode to at least {MIN_KEY_BYTES} bytes")
    return key


def sign(key: bytes, msg_id: str, timestamp: int, body: bytes) -> str:
    """The `webhook-signature` header value of the Standard Webhooks scheme."""
    signed = f"{msg_id}.{timestamp}.".encode() + body
    digest = hmac.new(key, signed, hashlib.sha256).digest()
    return "v1," + base64.b64encode(digest).decode("ascii")


def verify_signature(
    key: bytes,
    msg_id: str,
    timestamp: str,
    body: bytes,
    header: str,
    *,
    now: float,
    tolerance_s: int = 300,
) -> bool:
    """What a receiver does: a fresh timestamp and one matching `v1` signature."""
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs(now - ts) > tolerance_s:
        return False
    expected = sign(key, msg_id, ts, body)
    return any(hmac.compare_digest(expected, part) for part in header.split())


# --------------------------------------------------------------------------- configuration
class HookSecretsConfig(BaseModel):
    """Where hook secrets are read (ADR 0021): the environment by default."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: Literal["env", "file"] = "env"
    dir: str | None = None
    allow_unchecked_permissions: bool = False


class WebhookConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=HOOK_NAME_RE.pattern)
    url: str | None = None
    url_secret: str | None = None
    secret: str
    format: Literal["json", "slack"] = "json"
    events: tuple[str, ...] = Field(min_length=1)
    lines: tuple[str, ...] | None = None
    timeout_seconds: float = Field(default=5, ge=1, le=30)
    max_attempts: int = Field(default=3, ge=1, le=5)
    queue_size: int = Field(default=1000, ge=1, le=10_000)

    @field_validator("events")
    @classmethod
    def _events(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        unknown = sorted(set(value) - set(HOOK_EVENTS))
        if unknown:
            raise ValueError(f"unknown hook events {unknown}; known: {list(HOOK_EVENTS)}")
        return tuple(dict.fromkeys(value))

    @model_validator(mode="after")
    def _one_url(self) -> WebhookConfig:
        if (self.url is None) == (self.url_secret is None):
            raise ValueError(f"webhook {self.name}: set exactly one of url and url_secret")
        if self.format == "slack" and self.url_secret is None:
            raise ValueError(
                f"webhook {self.name}: format slack needs url_secret (the URL is a credential)"
            )
        return self


class HooksConfig(BaseModel):
    """The `hooks:` block of the server config (ADR 0029). Absent: no hooks."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed_hosts: tuple[str, ...] = Field(min_length=1)
    allow_private_addresses: bool = False
    in_demo: bool = False
    link_base: str | None = None
    secrets: HookSecretsConfig = Field(default_factory=HookSecretsConfig)
    webhooks: tuple[WebhookConfig, ...] = Field(min_length=1, max_length=MAX_HOOKS)

    @field_validator("allowed_hosts")
    @classmethod
    def _hosts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        out = []
        for item in value:
            host, _, port = item.partition(":") if item.count(":") == 1 else (item, "", "")
            name = normalise_host(host) if not is_ip_literal(host) else host
            if port and not port.isdigit():
                raise ValueError("allowed_hosts: a port must be a number")
            out.append(f"{name}:{port}" if port else name)
        return tuple(out)

    @model_validator(mode="after")
    def _unique(self) -> HooksConfig:
        names = [w.name for w in self.webhooks]
        if len(set(names)) != len(names):
            raise ValueError("hooks: webhook names must be unique")
        if self.link_base is not None:
            check_link_base(self.link_base, allow_private=self.allow_private_addresses)
        return self


def check_link_base(value: str, *, allow_private: bool = False) -> str:
    """decision 4: https (http only for local tests), no user info, query or fragment."""
    parts = urlsplit(value)
    if parts.scheme != "https" and not (parts.scheme == "http" and allow_private):
        raise HookConfigError("link_base must be an https URL")
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise HookConfigError("link_base must have a host and no user info, query or fragment")
    if not _LINK_PATH_RE.fullmatch(parts.path):
        raise HookConfigError("link_base path may hold only letters, digits and /._-")
    return value.rstrip("/")


# --------------------------------------------------------------------------- hooks
@dataclass
class WebhookHook:
    """One configured webhook. `secret` and a `url_secret` URL are held as `Secret`."""

    name: str
    url: str | Secret
    secret: Secret
    events: frozenset[str]
    format: Literal["json", "slack"] = "json"
    lines: frozenset[str] | None = None
    timeout_seconds: float = 5.0
    max_attempts: int = 3
    queue_size: int = 1000
    key: bytes = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if not HOOK_NAME_RE.fullmatch(self.name):
            raise HookConfigError("hook names are 1-64 of a-z, 0-9, _ and -")
        unknown = set(self.events) - set(HOOK_EVENTS)
        if unknown or not self.events:
            raise HookConfigError(f"hook {self.name}: unknown or no events")
        try:
            self.key = decode_key(self.secret.reveal())
        except HookConfigError as exc:
            raise HookConfigError(f"hook {self.name}: {exc}") from None

    def url_text(self) -> str:
        return self.url.reveal() if isinstance(self.url, Secret) else self.url


def hooks_from_config(config: HooksConfig, secrets: SecretsProvider) -> list[WebhookHook]:
    """Build the hooks, reading every secret by name. Fails closed, naming the hook only."""
    out = []
    for w in config.webhooks:
        secret = secrets.get(w.secret)
        if secret is None:
            raise HookConfigError(f"hook {w.name}: secret {w.secret} is not set")
        url: str | Secret
        if w.url_secret is not None:
            found = secrets.get(w.url_secret)
            if found is None:
                raise HookConfigError(f"hook {w.name}: url_secret {w.url_secret} is not set")
            url = found
        else:
            assert w.url is not None  # noqa: S101 (validated)
            url = w.url
        out.append(
            WebhookHook(
                name=w.name,
                url=url,
                secret=secret,
                events=frozenset(w.events),
                format=w.format,
                lines=frozenset(w.lines) if w.lines is not None else None,
                timeout_seconds=w.timeout_seconds,
                max_attempts=w.max_attempts,
                queue_size=w.queue_size,
            )
        )
    return out


# --------------------------------------------------------------------------- payload
@dataclass(frozen=True)
class _Event:
    record: AuditRecord
    event: str
    renotify: bool = False


def _hook_event(record: AuditRecord) -> str | None:
    """The hook event of a record, or None (decision 3)."""
    t = record.type
    data = record.data if isinstance(record.data, dict) else {}
    if t == "run.ended":
        return "run.failed" if data.get("status") in ("failed", "rejected") else None
    if t in ("gate.requested", "run.halted", "run.completed"):
        return None if record.run_id.startswith(CONTROL_PREFIX) else t
    if t == "andon.pulled":
        if data.get("scope") == "global":  # only the control chain's copy (review N1)
            return t if record.run_id.startswith(CONTROL_PREFIX) else None
        return None if record.run_id.startswith(CONTROL_PREFIX) else t
    return None


LineInfo = Callable[[str], "tuple[str | None, str | None]"]


def build_payload(
    ev: _Event,
    *,
    delivery: str,
    line: str | None,
    line_title: str | None,
    link_base: str | None,
) -> dict[str, Any]:
    """The fixed schema of decision 4, field by field. Never copies the record's data."""
    r = ev.record
    data = r.data if isinstance(r.data, dict) else {}
    control = r.run_id.startswith(CONTROL_PREFIX)
    run_id = None if control else _match(RUN_ID_RE, r.run_id)
    chain = _match(CONTROL_RE, r.run_id) if control else run_id
    gate = _match(GATE_RE, data.get("gate")) if ev.event == "gate.requested" else None
    request = _match(REQUEST_RE, data.get("request")) if ev.event == "gate.requested" else None
    if request is not None and run_id is not None and not request.startswith(run_id + ":"):
        request = None
    status: str | None = None
    if ev.event == "run.failed":
        status = data.get("status") if data.get("status") in ("failed", "rejected") else None
    elif ev.event == "run.completed":
        status = "completed"
    scope = automatic = None
    if ev.event == "andon.pulled":
        scope = data.get("scope") if data.get("scope") in ("run", "global") else None
        auto = data.get("automatic")
        automatic = auto if isinstance(auto, bool) else (False if control else None)
    url: str | None = None
    if link_base:
        if control:
            url = f"{link_base}/#/andon"
        elif run_id is not None:
            url = f"{link_base}/#/runs/{run_id}"
    return {
        "schema": SCHEMA,
        "delivery": delivery,
        "event": ev.event,
        "time": r.ts if isinstance(r.ts, str) else None,
        "run_id": run_id,
        "chain": chain,
        "line": _match(LINE_NAME_RE, line),
        "line_title": _match(LINE_TITLE_RE, line_title),
        "gate": gate,
        "request": request,
        "status": status,
        "scope": scope,
        "automatic": automatic,
        "event_seq": r.seq if isinstance(r.seq, int) else None,
        "event_hash": _match(_HASH_RE, r.hash),
        "url": url,
        "simulated": bool(r.simulated),
        "renotify": ev.renotify,
    }


_SLACK_ESCAPES = {"&": "&amp;", "<": "&lt;", ">": "&gt;"}


def _esc(value: Any) -> str:
    text = str(value)
    for a, b in _SLACK_ESCAPES.items():
        text = text.replace(a, b)
    return text


def slack_text(p: Mapping[str, Any]) -> str:
    """The Slack-compatible text, built only from the fixed fields (decision 10)."""
    line = p.get("line_title") or p.get("line") or "unknown line"
    run = p.get("run_id")
    where = f" Line: {_esc(line)}." + (f" Run `{_esc(run)}`." if run else "")
    event = p["event"]
    if event == "gate.requested":
        gate = p.get("gate") or "a gate"
        what = f"gate `{_esc(gate)}` is waiting for a decision."
    elif event == "andon.pulled":
        what = (
            "the Andon was pulled on every run (global stop)."
            if p.get("scope") == "global"
            else "the Andon was pulled on a run."
        )
        if p.get("scope") == "global":
            where = ""
    elif event == "run.halted":
        what = "a run stopped (Andon)."
    elif event == "run.failed":
        what = "a run ended without completing" + (
            f" ({_esc(p['status'])})." if p.get("status") else "."
        )
    else:
        what = "a run completed."
    again = " (sent again after a restart)" if p.get("renotify") else ""
    text = f"Magister{again}: {what}{where}"
    if p.get("url"):
        text += f" Open: <{_esc(p['url'])}>"
    return text


def encode_body(hook: WebhookHook, payload: Mapping[str, Any]) -> bytes:
    obj: Mapping[str, Any] = {"text": slack_text(payload)} if hook.format == "slack" else payload
    body = json.dumps(obj, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    if len(body) > MAX_BODY:  # cannot happen with the fixed schema; refuse rather than trim
        raise ValueError("payload too large")
    return body


# --------------------------------------------------------------------------- transport
class _Refused(Exception):
    """A final failure of one attempt, with its class (`refused_address`, `tls`, ...)."""

    def __init__(self, outcome: str) -> None:
        super().__init__(outcome)
        self.outcome = outcome


Resolver = Callable[[str, int], Sequence[str]]


def _system_resolve(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


class _PinnedConnection(http.client.HTTPConnection):
    """An HTTP(S) connection to an already checked address, keeping the name for SNI/Host."""

    def __init__(
        self, target: Target, address: str, timeout: float, context: ssl.SSLContext | None
    ) -> None:
        super().__init__(target.host, target.port, timeout=timeout)
        self.default_port = 443 if context is not None else 80  # Host header without :443
        self._address = address
        self._context = context

    def connect(self) -> None:
        # `self.sock` is set before the TLS handshake (review N-c), so the deadline timer's
        # `close()` also ends a handshake that a slow server drags out.
        self.sock = socket.create_connection((self._address, self.port), timeout=self.timeout)
        if self._context is not None:
            self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host)


@dataclass
class Transport:
    """Sends one request. Injectable for tests (`resolver`, `ssl_context`, `clock`)."""

    allowed_hosts: frozenset[str]
    allow_private: bool = False
    resolver: Resolver = _system_resolve
    ssl_context: ssl.SSLContext | None = None
    # `getaddrinfo` has no timeout: it runs in this small pool and is abandoned at the deadline.
    # Four threads are shared by every hook; a resolver that hangs on all four delays other
    # hooks' lookups until their own deadlines (each still bounded by `timeout_seconds`).
    _pool: concurrent.futures.ThreadPoolExecutor = field(
        default_factory=lambda: concurrent.futures.ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="magister-hook-dns"
        ),
        init=False,
        repr=False,
    )

    def post(self, url: str, headers: Mapping[str, str], body: bytes, timeout: float) -> int:
        """POST and return the HTTP status, or raise `_Refused` / `TimeoutError` / `OSError`.
        One overall deadline covers resolution, connect, TLS, send and read."""
        deadline = time.monotonic() + timeout
        try:
            target = check_url(
                url, allowed_hosts=self.allowed_hosts, allow_private=self.allow_private
            )
        except (HookConfigError, ValueError):  # review N-d: never an uncaught parse error
            raise _Refused("refused_url") from None
        future = self._pool.submit(self.resolver, target.host, target.port)
        try:
            addresses = future.result(timeout=max(0.0, deadline - time.monotonic()))
        except concurrent.futures.TimeoutError:
            raise TimeoutError("resolve") from None
        except OSError:
            raise _Refused("dns") from None
        if not addresses or not all(
            address_allowed(a, allow_private=self.allow_private) for a in addresses
        ):
            raise _Refused("refused_address")
        context = None
        if target.scheme == "https":
            context = self.ssl_context or ssl.create_default_context()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("deadline")
        conn = _PinnedConnection(target, addresses[0], remaining, context)
        timer = threading.Timer(remaining, conn.close)  # slow loris: the deadline closes it
        timer.daemon = True
        timer.start()
        try:
            conn.request("POST", target.path, body=body, headers=dict(headers))
            resp = conn.getresponse()
            resp.read(MAX_RESPONSE)
            if time.monotonic() > deadline:
                raise TimeoutError("deadline")
            return int(resp.status)
        except ssl.SSLError:
            if time.monotonic() > deadline:
                raise TimeoutError("deadline") from None
            raise _Refused("tls") from None
        except (http.client.HTTPException, OSError, AttributeError, ValueError) as exc:
            if time.monotonic() > deadline or isinstance(exc, (socket.timeout, TimeoutError)):
                raise TimeoutError("deadline") from None
            raise ConnectionError("connection") from None
        finally:
            timer.cancel()
            conn.close()

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


# --------------------------------------------------------------------------- dispatcher
def _outcome_retryable(outcome: str) -> bool:
    return outcome in ("timeout", "connection", "dns", "http_429") or outcome.startswith("http_5")


class _HookQueue:
    """A bounded per-hook queue. When full, the oldest event that is not a `gate.requested` is
    dropped first (review N6); `drops` counts them for the `hook.dropped` record."""

    def __init__(self, size: int) -> None:
        self.size = size
        self.items: collections.deque[_Event] = collections.deque()
        self.cond = threading.Condition()
        self.drops: dict[str, list[int]] = {}  # chain -> [count, first seq, last seq]

    def put(self, ev: _Event) -> None:
        with self.cond:
            if len(self.items) >= self.size:
                victim = next((e for e in self.items if e.event != "gate.requested"), None)
                if victim is None:
                    victim = self.items[0]
                self.items.remove(victim)
                d = self.drops.setdefault(victim.record.run_id, [0, victim.record.seq, 0])
                d[0] += 1
                d[1] = min(d[1], victim.record.seq)
                d[2] = max(d[2], victim.record.seq)
            self.items.append(ev)
            self.cond.notify()

    def take_drops(self) -> dict[str, list[int]]:
        with self.cond:
            drops, self.drops = self.drops, {}
            return drops


class HookDispatcher:
    """Queues, workers, retries and records for a set of hooks (ADR 0029)."""

    def __init__(
        self,
        hooks: Sequence[WebhookHook],
        *,
        allowed_hosts: Iterable[str],
        allow_private_addresses: bool = False,
        link_base: str | None = None,
        line_info: LineInfo | None = None,
        transport: Transport | None = None,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if len(hooks) > MAX_HOOKS:
            raise HookConfigError(f"at most {MAX_HOOKS} hooks")
        if len({h.name for h in hooks}) != len(hooks):
            raise HookConfigError("hook names must be unique")
        self.allowed_hosts = frozenset(allowed_hosts)
        self.allow_private = allow_private_addresses
        if allow_private_addresses:
            log.warning("hooks: allow_private_addresses is on: for local testing only")
        for h in hooks:  # every destination is checked at start, url_secret ones included
            try:
                check_url(
                    h.url_text(), allowed_hosts=self.allowed_hosts, allow_private=self.allow_private
                )
            except HookConfigError as exc:
                raise HookConfigError(f"hook {h.name}: {exc}") from None
        self.hooks = list(hooks)
        self.link_base = (
            check_link_base(link_base, allow_private=allow_private_addresses) if link_base else None
        )
        self.line_info = line_info
        self._transport = transport or Transport(self.allowed_hosts, allow_private_addresses)
        self._stop = threading.Event()
        self._sleep = sleep or (lambda s: self._stop.wait(s) and None)
        self._clock = clock
        self._queues = {h.name: _HookQueue(h.queue_size) for h in hooks}
        self._wanted = frozenset(e for h in hooks for e in h.events)
        self._engine: Engine | None = None
        self._workers: list[threading.Thread] = []
        self._accepting = True
        self._global_pulled = False
        self._line_cache: dict[str, str | None] = {}
        # run id -> {hook: last undelivered event}: a delivery clears only its own hook's mark
        self._failures: collections.OrderedDict[str, dict[str, str]] = collections.OrderedDict()
        self._lock = threading.Lock()
        self._busy: dict[str, _Event | None] = {h.name: None for h in hooks}
        _DISPATCHERS.add(self)

    # ----------------------------------------------------------- the observer side
    def offer(self, record: AuditRecord) -> None:
        """Called for every stored record, under the engine's locks: cheap, never blocks,
        never writes. The wrapper also guards it (review B2)."""
        if record.type not in _RECORD_TYPES or not self._accepting:
            return
        if record.run_id.startswith(CONTROL_PREFIX) and record.type in (
            "andon.pulled",
            "andon.released",
        ):
            self._global_pulled = record.type == "andon.pulled"
        event = _hook_event(record)
        if event is None or event not in self._wanted:
            return
        if event == "run.halted" and self._global_pulled:
            return  # covered by the global Andon notification (review N1)
        ev = _Event(record, event)
        for h in self.hooks:
            if event in h.events:
                self._queues[h.name].put(ev)

    # ----------------------------------------------------------- lifecycle
    def bind(self, engine: Engine) -> None:
        """Start delivering, after the engine is built and (if any) restored (review B3)."""
        if self._engine is not None:
            raise RuntimeError("the dispatcher is already bound")
        self._engine = engine
        self._global_pulled = engine.global_andon is not None
        self._rebuild_index()
        for h in self.hooks:
            t = threading.Thread(
                target=self._work, args=(h,), name=f"magister-hook-{h.name}", daemon=True
            )
            t.start()
            self._workers.append(t)

    def renotify_pending(self, runs: Iterable[Run]) -> int:
        """After a restart: queue once more the latest `gate.requested` of every pending gate
        (decision 11). Returns how many were queued."""
        from .engine import RunStatus

        count = 0
        for run in runs:
            if run.status is not RunStatus.AWAITING_GATE or run.pending_gate is None:
                continue
            latest = None
            for r in run.audit.records():
                if r.type == "gate.requested":
                    latest = r
            if latest is None:
                continue
            ev = _Event(latest, "gate.requested", renotify=True)
            for h in self.hooks:
                if "gate.requested" in h.events:
                    self._queues[h.name].put(ev)
                    count += 1
        return count

    def close(self, timeout: float = 10.0) -> None:
        """Stop accepting, drain until the deadline, record what is left as `shutdown`, and
        never wait longer than `timeout` (workers are daemons)."""
        self._accepting = False
        deadline = time.monotonic() + timeout
        if self._engine is None:  # never bound: nothing was sent, nothing can be recorded
            for q in self._queues.values():
                with q.cond:
                    q.items.clear()
            self._transport.close()
            return
        for q in self._queues.values():
            with q.cond:
                q.cond.notify_all()
        while time.monotonic() < deadline and any(
            q.items or self._busy[name] is not None for name, q in self._queues.items()
        ):
            time.sleep(0.02)
        self._stop.set()
        for q in self._queues.values():
            with q.cond:
                q.cond.notify_all()
        for t in self._workers:
            t.join(max(0.0, deadline - time.monotonic()))
        for h in self.hooks:
            q = self._queues[h.name]
            with q.cond:
                left = list(q.items)
                q.items.clear()
            busy = self._busy[h.name]
            if busy is not None:
                left.insert(0, busy)
            for ev in left:
                self._record(h, ev, "hook.failed", uuid.uuid4().hex, ["shutdown"], 0.0)
            self._flush_drops(h)
        self._transport.close()

    # ----------------------------------------------------------- "not delivered" index
    def failure(self, run_id: str) -> str | None:
        """The last undelivered event of a run, if any (for the Control Room's mark)."""
        with self._lock:
            marks = self._failures.get(run_id)
            return next(reversed(marks.values())) if marks else None

    def _note_failure(self, run_id: str, hook: str, event: str) -> None:
        with self._lock:
            self._failures.setdefault(run_id, {})[hook] = event
            self._failures.move_to_end(run_id)
            while len(self._failures) > _INDEX_RUNS:
                self._failures.popitem(last=False)

    def _clear_failure(self, run_id: str, hook: str) -> None:
        with self._lock:
            marks = self._failures.get(run_id)
            if marks is not None:
                marks.pop(hook, None)
                if not marks:
                    del self._failures[run_id]

    def _rebuild_index(self) -> None:
        engine = self._engine
        chain = engine.control_chain_id if engine is not None else None
        if engine is None or chain is None:
            return
        for r in engine._store.records(chain):
            if r.type in ("hook.failed", "hook.dropped") and isinstance(r.data, dict):
                runs = (
                    [r.data.get("chain")]
                    if r.type == "hook.failed"
                    else list((r.data.get("runs") or {}).keys())
                )
                for rid in runs:
                    if isinstance(rid, str) and not rid.startswith(CONTROL_PREFIX):
                        hook = str(r.data.get("hook", ""))
                        self._note_failure(rid, hook, str(r.data.get("event", "dropped")))
            elif r.type == "hook.delivered" and isinstance(r.data, dict):
                self._clear_failure(str(r.data.get("chain")), str(r.data.get("hook", "")))

    # ----------------------------------------------------------- workers
    def _work(self, hook: WebhookHook) -> None:
        q = self._queues[hook.name]
        while True:
            with q.cond:
                if not q.items and self._accepting and not self._stop.is_set():
                    q.cond.wait(1.0)
                if self._stop.is_set():
                    return
                if not q.items and not self._accepting:
                    return  # drained after close()
                ev = q.items.popleft() if q.items else None
                self._busy[hook.name] = ev
            try:
                self._flush_drops(hook)
                if ev is not None:
                    self._deliver(hook, ev)
            except Exception:  # a worker never dies on one event
                log.exception("hook %s: delivery error", hook.name)
            finally:
                self._busy[hook.name] = None

    def _line(self, run_id: str) -> tuple[str | None, str | None]:
        if self.line_info is not None:
            try:
                key, title = self.line_info(run_id)
            except Exception:
                return None, None
            return _match(LINE_KEY_RE, key), _match(LINE_TITLE_RE, title)
        if run_id.startswith(CONTROL_PREFIX) or self._engine is None:
            return None, None
        if run_id not in self._line_cache:
            first = self._engine._store.records(run_id)[:1]
            name = first[0].data.get("line") if first and isinstance(first[0].data, dict) else None
            self._line_cache[run_id] = _match(LINE_NAME_RE, name)
        return self._line_cache[run_id], None

    def _deliver(self, hook: WebhookHook, ev: _Event) -> None:
        line, title = self._line(ev.record.run_id)
        control = ev.record.run_id.startswith(CONTROL_PREFIX)  # a global stop concerns every line
        if hook.lines is not None and not control and line not in hook.lines:
            return
        delivery = "hd_" + uuid.uuid4().hex
        payload = build_payload(
            ev, delivery=delivery, line=line, line_title=title, link_base=self.link_base
        )
        if payload["run_id"] is None and not ev.record.run_id.startswith(CONTROL_PREFIX):
            log.warning(
                "hook %s: run id of event %s is not in a linkable shape", hook.name, ev.event
            )
        body = encode_body(hook, payload)
        outcomes: list[str] = []
        started = time.monotonic()
        with telemetry.tracer.start_as_current_span(
            "magister.hook.deliver",
            attributes={"magister.hook": hook.name, "magister.event": ev.event},
        ):
            for attempt in range(hook.max_attempts):
                if attempt:
                    wait = _BACKOFF[min(attempt - 1, len(_BACKOFF) - 1)]
                    self._sleep(min(30.0, wait * (1 + random.uniform(0, 0.25))))  # noqa: S311
                    if self._stop.is_set():
                        outcomes.append("shutdown")
                        break
                ts = int(self._clock())
                headers = {
                    "Content-Type": "application/json",
                    "User-Agent": f"magister-hooks/{__version__}",
                    "webhook-id": delivery,
                    "webhook-timestamp": str(ts),
                    "webhook-signature": sign(hook.key, delivery, ts, body),
                }
                t0 = time.monotonic()
                outcome = self._attempt(hook, headers, body)
                telemetry.hook_attempt_seconds.record(time.monotonic() - t0, {"hook": hook.name})
                outcomes.append(outcome)
                if outcome.startswith("http_2") or not _outcome_retryable(outcome):
                    break
        elapsed = (time.monotonic() - started) * 1000
        ok = outcomes and outcomes[-1].startswith("http_2")
        self._record(
            hook, ev, "hook.delivered" if ok else "hook.failed", delivery, outcomes, elapsed
        )

    def _attempt(self, hook: WebhookHook, headers: Mapping[str, str], body: bytes) -> str:
        try:
            status = self._transport.post(hook.url_text(), headers, body, hook.timeout_seconds)
        except _Refused as exc:
            return exc.outcome
        except TimeoutError:
            return "timeout"
        except (ConnectionError, OSError):
            return "connection"
        return f"http_{status}"

    # ----------------------------------------------------------- records
    def _control(self) -> Any:
        assert self._engine is not None  # noqa: S101
        return self._engine.control_log()  # never cached: restore may replace it

    def _record(
        self,
        hook: WebhookHook,
        ev: _Event,
        type_: str,
        delivery: str,
        outcomes: list[str],
        elapsed_ms: float,
    ) -> None:
        r = ev.record
        chain = (
            r.run_id if (RUN_ID_RE.fullmatch(r.run_id) or CONTROL_RE.fullmatch(r.run_id)) else None
        )
        if type_ == "hook.failed":
            log.warning(
                "hook %s: %s not delivered (%s)",
                hook.name,
                ev.event,
                outcomes[-1] if outcomes else "?",
            )
            if not r.run_id.startswith(CONTROL_PREFIX):
                self._note_failure(r.run_id, hook.name, ev.event)
        elif not r.run_id.startswith(CONTROL_PREFIX):
            self._clear_failure(r.run_id, hook.name)
        telemetry.hook_deliveries.add(
            1, {"hook": hook.name, "event": ev.event, "outcome": type_.split(".")[1]}
        )
        if self._engine is None:
            return
        try:
            self._control().append(
                type_,
                "magister",
                hook=hook.name,
                delivery=delivery,
                chain=chain,
                event=ev.event,
                event_seq=r.seq,
                event_hash=r.hash,
                attempts=len([o for o in outcomes if o != "shutdown"]),
                outcomes=outcomes,
                elapsed_ms=round(elapsed_ms, 1),
                renotify=ev.renotify,
            )
        except Exception as exc:
            log.error("hook %s: delivery record not written (%s)", hook.name, type(exc).__name__)
            telemetry.hook_record_errors.add(1)

    def _flush_drops(self, hook: WebhookHook) -> None:
        drops = self._queues[hook.name].take_drops()
        if not drops:
            return
        count = sum(d[0] for d in drops.values())
        log.warning("hook %s: %d event(s) dropped, queue full", hook.name, count)
        telemetry.hook_deliveries.add(
            count, {"hook": hook.name, "event": "any", "outcome": "dropped"}
        )
        runs = {
            rid: {"first_event_seq": d[1], "last_event_seq": d[2], "count": d[0]}
            for rid, d in list(drops.items())[:100]
            if RUN_ID_RE.fullmatch(rid) or CONTROL_RE.fullmatch(rid)
        }
        for rid in runs:
            if not rid.startswith(CONTROL_PREFIX):
                self._note_failure(rid, hook.name, "dropped")
        if self._engine is None:
            return
        try:
            self._control().append(
                "hook.dropped", "magister", hook=hook.name, count=count, runs=runs
            )
        except Exception as exc:
            log.error("hook %s: drop record not written (%s)", hook.name, type(exc).__name__)
            telemetry.hook_record_errors.add(1)

    def queue_depth(self, name: str) -> int:
        return len(self._queues[name].items)


# --------------------------------------------------------------------------- the wrapper
class ObservedAuditStore:
    """Wraps an `AuditStore`; offers each stored record to a dispatcher. The engine needs no
    change: pass this as its store. The observer part never raises (review B2): `AuditLog`
    moves its head only after the store returns, so an exception here would break the chain."""

    def __init__(self, inner: AuditStore, dispatcher: HookDispatcher) -> None:
        self.inner = inner
        self.dispatcher = dispatcher

    def append(self, record: AuditRecord) -> None:
        self.inner.append(record)  # its errors propagate, exactly as without hooks
        try:
            self.dispatcher.offer(record)
        except Exception:
            log.error("hook observer failed on a %s record", record.type)
            telemetry.hook_observer_errors.add(1)

    def records(self, run_id: str) -> list[AuditRecord]:
        return self.inner.records(run_id)

    def run_ids(self) -> list[str]:
        return self.inner.run_ids()

    def __getattr__(self, name: str) -> Any:  # close() and other extras of the inner store
        return getattr(self.inner, name)


def observe(store: AuditStore, dispatcher: HookDispatcher) -> ObservedAuditStore:
    return ObservedAuditStore(store, dispatcher)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


_DISPATCHERS: weakref.WeakSet[HookDispatcher] = weakref.WeakSet()


def _queue_depths(_: Any) -> Iterable[Observation]:
    for d in list(_DISPATCHERS):
        for h in d.hooks:
            yield Observation(d.queue_depth(h.name), {"hook": h.name})


telemetry.meter.create_observable_gauge(
    "magister.hooks.queue_depth", callbacks=[_queue_depths], description="Events queued per hook"
)
