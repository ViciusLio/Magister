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
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from ..principals import Principal, PrincipalKind
from .config import PrincipalConfig, TokenDirectory, is_loopback
from .identity_config import (
    HEADER_NAME,
    RESERVED_HEADERS,
    IdentityConfig,
    Network,
    networks,
)

log = logging.getLogger("magister.server.identity")

MAX_HEADER_VALUE = 256
LOOPBACK_NETWORKS: tuple[Network, ...] = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
)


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
        if not re.fullmatch(HEADER_NAME, name) or name in RESERVED_HEADERS:
            raise ValueError("the identity header must be a custom x- header set by the proxy")
        if not trusted_proxies:
            raise ValueError("a trusted-header identity needs at least one trusted proxy")
        self._header = name
        self._trusted = tuple(
            networks([n])[0] if isinstance(n, str) else n for n in trusted_proxies
        )
        self._people = {
            p.id: p for p in principals if p.kind is PrincipalKind.HUMAN and p.role is not None
        }
        self._all = tuple(principals)
        self._tokens = tokens

    @property
    def name(self) -> str:
        return "trusted_header"

    def principals(self) -> Sequence[Principal]:
        return self._all

    def _trusted_peer(self, peer: str | None) -> bool:
        address = _peer_address(peer)
        return address is not None and any(address in n for n in self._trusted)

    def authenticate(self, credentials: Credentials) -> Principal | None:
        if credentials.token is not None:
            return self._tokens.authenticate(credentials) if self._tokens else None
        try:
            values = credentials.headers.get(self._header, ())
        except Exception:  # a hostile mapping: no identity, not an error page
            return None
        if not values:
            return None
        if not self._trusted_peer(credentials.peer):
            log.warning(
                "identity header from an untrusted address ignored: %.64s", credentials.peer
            )
            return None
        if len(values) != 1 or not isinstance(values[0], str):
            log.warning("identity header sent more than once: request refused")
            return None
        value = values[0].strip()
        if not value or len(value) > MAX_HEADER_VALUE or not value.isprintable():
            return None
        found = self._people.get(value.casefold())
        if found is None:
            log.warning("identity header names a person not in the server config")  # no value
        return found


class IdentityConfigError(ValueError):
    """The identity section cannot be used as configured (never contains a secret)."""


def build_identity(
    config: IdentityConfig, entries: Sequence[PrincipalConfig], *, bind_host: str | None
) -> IdentityProvider:
    """The provider the config selects. `bind_host`: the address the server listens on
    (None when not known, which counts as not loopback). The trusted-header provider refuses
    to start unless the server listens on loopback only or `trusted_proxies` is set."""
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
        if bind_host is None or not is_loopback(bind_host):
            raise IdentityConfigError(
                "identity: trusted_header on a non-loopback address needs trusted_proxies "
                "(the proxy's address): otherwise anyone who can reach the server can claim "
                "to be anyone"
            )
        trusted = LOOPBACK_NETWORKS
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
