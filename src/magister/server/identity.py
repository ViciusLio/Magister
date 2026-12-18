"""Who is making a request, behind one interface (ADR 0021). No web dependency here.

The Control Room turns each request into `Credentials` (the token it presents, its headers and
the address of the machine that opened the connection) and asks an `IdentityProvider` for the
`Principal`. Authorisation is not done here: the engine checks the principal's role.

Two providers ship with the server:

- `TokenDigestIdentity` (the default): the bearer token's SHA-256 digest must match a
  principal's `token_sha256` in the server config. This is the beta's behaviour.
- `TrustedHeaderIdentity` (off unless configured): a reverse proxy that has already signed the
  person in (oauth2-proxy in front of an OIDC provider, for example) names them in a header.
  Anyone who can reach the server without going through that proxy can write the header too,
  so the header is believed only from configured proxy addresses, only once per request, and
  only for a person listed in the server config. A presented token still decides on its own.

Rules for every provider (the contract tests in `tests/test_identity_contract.py` hold each
implementation to them):

- `authenticate` returns a principal from `principals()`, or None. It never raises on what a
  client sent, however malformed, and never logs a token or a header value.
- No credentials, or unknown ones, give None.
- The same credentials give the same answer.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from ..principals import Principal, PrincipalKind
from .config import PrincipalConfig, TokenDirectory
from .identity_config import IdentityConfig, Network, header_allowed, networks

log = logging.getLogger("magister.server.identity")

MAX_HEADER_VALUE = 256
WARN_EVERY_SECONDS = 60.0


class _Throttled:
    """One warning per message per minute: any client can trigger these, so they must not
    flood the log. The count of repeats goes with the next line."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._last: dict[str, float] = {}
        self._skipped: dict[str, int] = {}
        self._lock = threading.Lock()

    def warning(self, message: str) -> None:
        now = self._clock()
        with self._lock:
            last = self._last.get(message)
            if last is not None and now - last < WARN_EVERY_SECONDS:
                self._skipped[message] = self._skipped.get(message, 0) + 1
                return
            self._last[message] = now
            skipped = self._skipped.pop(message, 0)
        log.warning("%s (%d more since the last report)", message, skipped)


@dataclass(frozen=True)
class Credentials:
    """What a request presents. `token`: a bearer token or the one typed at sign-in (None
    when there is none). `headers`: lower-case names to every value sent under that name.
    `peer`: the address of the machine that opened the connection (not a forwarded one)."""

    token: str | None = None
    headers: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    peer: str | None = None


@runtime_checkable
class IdentityProvider(Protocol):
    @property
    def name(self) -> str: ...

    def principals(self) -> Sequence[Principal]:
        """Everyone this provider can return: the directory the engine checks against."""
        ...

    def authenticate(self, credentials: Credentials) -> Principal | None:
        """The principal these credentials prove, or None."""
        ...

    def asserts_identity(self, credentials: Credentials) -> bool:
        """True when the request itself claims an identity this provider reads (a header, not
        a token), valid or not. The Control Room then never falls back to a session cookie:
        a claim that fails ends the session instead of being ignored."""
        ...


class TokenDigestIdentity:
    """Bearer tokens checked against SHA-256 digests in the server config (the default)."""

    def __init__(self, entries: Sequence[PrincipalConfig]) -> None:
        self._directory = TokenDirectory(entries)
        self._principals = tuple(e.principal() for e in entries)

    @property
    def name(self) -> str:
        return "tokens"

    def principals(self) -> Sequence[Principal]:
        return self._principals

    def authenticate(self, credentials: Credentials) -> Principal | None:
        token = credentials.token
        if not isinstance(token, str):
            return None
        try:
            return self._directory.lookup(token)
        except UnicodeError:  # a lone surrogate sent as a JSON escape cannot be hashed
            return None

    def asserts_identity(self, credentials: Credentials) -> bool:
        return False  # only tokens, which the caller presents explicitly


def _peer_address(peer: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not peer or len(peer) > 64:
        return None
    try:
        address = ipaddress.ip_address(peer.strip("[]"))
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


class TrustedHeaderIdentity:
    """People named by a header that a signing-in reverse proxy sets (oauth2-proxy, for one).

    - The header is believed only from a peer address in `trusted_proxies`, and only when it
      is sent exactly once with a value of at most 256 printable characters.
    - The value must equal (ignoring case) the id of a human principal with a role in
      `principals`; a person the proxy lets in but the config does not list gets None. Agents
      and systems cannot be named by the header.
    - A presented token is checked by `tokens` and decides alone: a wrong token is not
      rescued by the header. Without `tokens`, a token gives None.
    """

    def __init__(
        self,
        *,
        header: str,
        trusted_proxies: Sequence[str | Network],
        principals: Sequence[Principal],
        tokens: IdentityProvider | None = None,
    ) -> None:
        name = header.strip().lower()
        if not header_allowed(name):
            raise ValueError("the identity header must be a custom x- header set by the proxy")
        if not trusted_proxies:
            raise ValueError("a trusted-header identity needs at least one trusted proxy")
        self._header = name
        self._trusted = tuple(
            networks([n])[0] if isinstance(n, str) else n for n in trusted_proxies
        )
        self._people = {
            p.id.casefold(): p
            for p in principals
            if p.kind is PrincipalKind.HUMAN and p.role is not None
        }
        self._all = tuple(principals)
        self._tokens = tokens
        self._warn = _Throttled()

    @property
    def name(self) -> str:
        return "trusted_header"

    def principals(self) -> Sequence[Principal]:
        return self._all

    def _trusted_peer(self, peer: str | None) -> bool:
        address = _peer_address(peer)
        return address is not None and any(address in n for n in self._trusted)

    def _values(self, credentials: Credentials) -> tuple[str, ...]:
        try:
            values = credentials.headers.get(self._header, ())
            return tuple(values) if values else ()
        except Exception:  # a hostile mapping: treated as a claim that fails
            return ("",)

    def asserts_identity(self, credentials: Credentials) -> bool:
        return credentials.token is None and bool(self._values(credentials))

    def authenticate(self, credentials: Credentials) -> Principal | None:
        if credentials.token is not None:
            return self._tokens.authenticate(credentials) if self._tokens else None
        values = self._values(credentials)
        if not values:
            return None
        if not self._trusted_peer(credentials.peer):
            self._warn.warning("identity header from an untrusted address ignored")
            return None
        if len(values) != 1 or not isinstance(values[0], str):
            self._warn.warning("identity header sent more than once: request refused")
            return None
        value = values[0].strip()
        if not value or len(value) > MAX_HEADER_VALUE or not value.isprintable():
            return None
        found = self._people.get(value.casefold())
        if found is None:  # never the value: it is personal data
            self._warn.warning("identity header names a person not in the server config")
        return found


class IdentityConfigError(ValueError):
    """The identity section cannot be used as configured (never contains a secret)."""


FORWARDED_ENV = "FORWARDED_ALLOW_IPS"  # uvicorn and gunicorn: whose X-Forwarded-For to trust


def build_identity(
    config: IdentityConfig,
    entries: Sequence[PrincipalConfig],
    *,
    bind_host: str | None,
    peer_is_direct: bool = False,
    environ: Mapping[str, str] | None = None,
) -> IdentityProvider:
    """The provider the config selects. The trusted-header provider refuses to start (fails
    closed) unless:
    - `trusted_proxies` is explicit and non-empty: loopback is never trusted implicitly,
      since a proxy on the same host turns every remote user into a loopback client;
    - `peer_is_direct`: the launcher states that the ASGI server will not rewrite the client
      address from forwarding headers. `magister serve` does (it turns proxy headers off in
      this mode); any other launcher must say so explicitly, or the header is not trusted;
    - `FORWARDED_ALLOW_IPS` is not set in `environ` (default: the process environment), since
      it tells uvicorn and gunicorn to rewrite the client address.
    `bind_host` (the address the server listens on, None when not known) is only used in
    error messages."""
    tokens = TokenDigestIdentity(entries)
    if config.provider == "tokens":
        if config.header is not None or config.trusted_proxies:
            raise IdentityConfigError(
                "identity: header and trusted_proxies are only used with provider: trusted_header"
            )
        return tokens
    if config.header is None:
        raise IdentityConfigError("identity: provider trusted_header needs header: X-...")
    trusted: Sequence[str | Network] = config.trusted_proxies
    if not trusted:
        where = f" (listening on {bind_host})" if bind_host else ""
        raise IdentityConfigError(
            f"identity: trusted_header needs trusted_proxies{where}: the proxy's own address, "
            "for example [127.0.0.1] when it runs on this host. Without it, anyone who can "
            "reach the server could claim to be anyone"
        )
    if not peer_is_direct:
        raise IdentityConfigError(
            "identity: trusted_header needs the real address of the proxy, and this server "
            "may take it from X-Forwarded-For: start it with magister serve (which turns "
            "proxy headers off in this mode)"
        )
    env = os.environ if environ is None else environ
    if env.get(FORWARDED_ENV) is not None:
        raise IdentityConfigError(
            f"identity: trusted_header is refused while {FORWARDED_ENV} is set: it makes the "
            "server take the client address from X-Forwarded-For. Unset it"
        )
    return TrustedHeaderIdentity(
        header=config.header,
        trusted_proxies=trusted,
        principals=tokens.principals(),
        tokens=tokens,
    )


__all__ = [
    "Credentials",
    "IdentityConfig",
    "IdentityConfigError",
    "IdentityProvider",
    "TokenDigestIdentity",
    "TrustedHeaderIdentity",
    "build_identity",
]
