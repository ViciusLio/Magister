"""The `identity:` section of the server config (ADR 0021). Kept apart from `identity` so
that `config` can use it without an import cycle. No web dependency here."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Network = ipaddress.IPv4Network | ipaddress.IPv6Network
# The identity header must be a custom one the proxy sets: never a header that browsers,
# HTTP itself or the Control Room already give a meaning to.
HEADER_NAME = r"^x-[a-z0-9][a-z0-9-]{0,62}$"
RESERVED_HEADERS = frozenset(
    {
        "x-csrf-token",
        "x-magister-poll",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-proto",
        "x-real-ip",
    }
)


def networks(values: Iterable[str]) -> tuple[Network, ...]:
    return tuple(ipaddress.ip_network(v.strip(), strict=False) for v in values)


class IdentityConfig(BaseModel):
    """The `identity:` section of the server config. Default: bearer token digests."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: Literal["tokens", "trusted_header"] = "tokens"
    # trusted_header only: the header the proxy sets (oauth2-proxy: X-Forwarded-Email with
    # --pass-user-headers, or X-Auth-Request-Email with --set-xauthrequest).
    header: str | None = Field(default=None, max_length=64)
    # trusted_header only: addresses or networks of the proxy. Default: loopback, and only
    # when the server itself is bound to loopback.
    trusted_proxies: tuple[str, ...] = Field(default=(), max_length=64)

    @field_validator("trusted_proxies")
    @classmethod
    def _parse(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        try:
            nets = networks(values)
        except ValueError:
            raise ValueError("trusted_proxies: addresses or CIDR networks only") from None
        for net in nets:
            if net.prefixlen == 0:
                raise ValueError("trusted_proxies: a network covering every address is refused")
        return tuple(str(n) for n in nets)

    @field_validator("header")
    @classmethod
    def _header(cls, value: str | None) -> str | None:
        if value is None:
            return None
        name = value.strip().lower()
        if not re.fullmatch(HEADER_NAME, name) or name in RESERVED_HEADERS:
            raise ValueError("header must be a custom x- header that the proxy sets")
        return name
