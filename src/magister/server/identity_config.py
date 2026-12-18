"""The `identity:` section of the server config (ADR 0021). Kept apart from `identity` so
that `config` can use it without an import cycle. No web dependency here."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

Network = ipaddress.IPv4Network | ipaddress.IPv6Network
# The identity header must be a custom one the proxy sets: never a header that browsers,
# HTTP itself or the Control Room already give a meaning to.
HEADER_NAME = r"^x-[a-z0-9][a-z0-9-]{0,62}$"
RESERVED_HEADERS = frozenset(
    {
        "x-csrf-token",
        "x-magister-poll",
        "x-real-ip",
        "x-requested-with",
        "x-original-url",
        "x-original-uri",
        "x-rewrite-url",
        "x-http-method-override",
    }
)
# Of the x-forwarded-* family only these name a person; the others describe the connection.
FORWARDED_IDENTITY = frozenset(
    {"x-forwarded-email", "x-forwarded-user", "x-forwarded-preferred-username"}
)
MIN_PREFIX = {4: 16, 6: 48}  # narrowest allowed trusted_proxies networks: /16 and /48


def header_allowed(name: str) -> bool:
    """A custom x- header that names a person, not one with another meaning."""
    if not re.fullmatch(HEADER_NAME, name) or name in RESERVED_HEADERS:
        return False
    return not name.startswith("x-forwarded-") or name in FORWARDED_IDENTITY


def networks(values: Iterable[str]) -> tuple[Network, ...]:
    return tuple(ipaddress.ip_network(v.strip(), strict=True) for v in values)


def identity_provider_kind(config: HasIdentity) -> str:
    """The identity provider a server config selects ("tokens" or "trusted_header"). For
    checks that must refuse a combination, such as the loopback demo mode of ADR 0020, which
    shows tokens to loopback clients and so cannot run behind a header-trusting proxy
    (Architect decision A, ADR 0021)."""
    return config.identity.provider


DEMO_REFUSAL = (
    "--demo cannot be used with identity provider trusted_header: behind a proxy on the same "
    "host every remote user is a loopback client, and the demo shows tokens to those"
)


class IdentityConfig(BaseModel):
    """The `identity:` section of the server config. Default: bearer token digests."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: Literal["tokens", "trusted_header"] = "tokens"
    # trusted_header only: the header the proxy sets (oauth2-proxy: X-Forwarded-Email with
    # --pass-user-headers, or X-Auth-Request-Email with --set-xauthrequest).
    header: str | None = Field(default=None, max_length=64)
    # trusted_header only, and required with it: addresses or networks of the proxy. Never
    # implied: loopback is not trusted unless listed.
    trusted_proxies: tuple[str, ...] = Field(default=(), max_length=64)

    @field_validator("trusted_proxies")
    @classmethod
    def _parse(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        try:
            nets = networks(values)
        except ValueError:
            raise ValueError(
                "trusted_proxies: addresses or CIDR networks only, with no host bits set "
                "(10.0.0.0/8, not 10.0.0.5/8)"
            ) from None
        for net in nets:
            if net.prefixlen < MIN_PREFIX[net.version]:
                raise ValueError(
                    "trusted_proxies: networks wider than /16 (IPv4) or /48 (IPv6) are refused; "
                    "list the proxy's own address"
                )
        return tuple(str(n) for n in nets)

    @field_validator("header")
    @classmethod
    def _header(cls, value: str | None) -> str | None:
        if value is None:
            return None
        name = value.strip().lower()
        if not header_allowed(name):
            raise ValueError("header must be a custom x- header that the proxy sets")
        return name


class HasIdentity(Protocol):
    """Anything with an `identity` section: the server config."""

    @property
    def identity(self) -> IdentityConfig: ...
