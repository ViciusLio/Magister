"""The host's `connectors:` section (ADR 0031, decision 2) and the opened connectors.

Only the host says where results go, which line keys may use a connector and how large a file
may be. The checks here run once, when the server starts, and stop it on any doubt.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..errors import MagisterError
from . import DEFAULT_WRITE_BYTES, MAX_WRITE_BYTES, Connector, ConnectorError
from .folder import FolderConnector

if TYPE_CHECKING:
    from ..hosting import LineSpec

LIVE_SUFFIX = "_live"
_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
_LINE_KEY = re.compile(r"[a-z0-9_]{1,60}")


class ConnectorSetupError(MagisterError):
    """The connectors of a server config cannot be used. Never quotes a path."""


class ConnectorConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    kind: Literal["folder"]
    label: str = Field(min_length=1, max_length=80)  # what people see at the gate
    write: str = Field(min_length=1, max_length=4096)  # an absolute path that already exists
    lines: tuple[str, ...] = Field(min_length=1, max_length=200)
    max_write_bytes: int = Field(default=DEFAULT_WRITE_BYTES, ge=1, le=MAX_WRITE_BYTES)

    @field_validator("label")
    @classmethod
    def _printable(cls, value: str) -> str:
        if not value.isprintable() or not value.strip():
            raise ValueError("a label is one line of printable text")
        return value

    @field_validator("lines")
    @classmethod
    def _keys(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for key in value:
            if not _LINE_KEY.fullmatch(key):
                raise ValueError("line names are a-z, 0-9 and _")
        return value


def check_names(connectors: Mapping[str, ConnectorConfig]) -> None:
    for name in connectors:
        if not _NAME.fullmatch(name):
            raise ValueError("connectors: a name is 1 to 40 of a-z, 0-9 and _, a letter first")


@dataclass
class OpenConnectors:
    """The connectors of a running server and who may use them."""

    configs: Mapping[str, ConnectorConfig] = field(default_factory=dict)
    opened: dict[str, Connector] = field(default_factory=dict)

    def for_line(self, key: str) -> dict[str, Connector]:
        """The connectors granted to one hosted line key. The engine sees only a line's name,
        which a key and its live variant share, so this is decided here, per key."""
        return {n: c for n, c in self.opened.items() if key in self.configs[n].lines}

    def label(self, name: str) -> str | None:
        config = self.configs.get(name)
        return config.label if config is not None else None

    def close(self) -> None:
        for connector in self.opened.values():
            if isinstance(connector, FolderConnector):
                connector.close()


def open_connectors(
    configs: Mapping[str, ConnectorConfig], *, protected: Sequence[Path] = ()
) -> OpenConnectors:
    """Open and probe every connector. `protected`: the paths no connector folder may overlap;
    each connector's folder is added for the ones after it."""
    result = OpenConnectors(dict(configs))
    taken: list[str] = [str(p) for p in protected]
    try:
        for name, config in configs.items():
            try:
                connector = FolderConnector(
                    config.write, max_write_bytes=config.max_write_bytes, forbidden=taken
                )
                result.opened[name] = connector
                connector.check()
            except ConnectorError as exc:
                raise ConnectorSetupError(f"connector '{name}': {exc}") from None
            taken.append(config.write)
    except BaseException:
        result.close()
        raise
    return result


def check_lines(
    configs: Mapping[str, ConnectorConfig],
    lines: Mapping[str, LineSpec],
    live: Mapping[str, object] | None = None,
) -> None:
    """Every hosted line that saves has its connector, and no connector mixes made-up results
    with real ones. ConnectorSetupError, naming the line and the connector."""

    def is_live(key: str) -> bool:
        spec = lines.get(key)
        return (
            key in (live or {})
            or key.endswith(LIVE_SUFFIX)
            or (spec is not None and spec.simulated is not True)
        )

    for name, config in configs.items():
        real = [k for k in config.lines if is_live(k)]
        made_up = [k for k in config.lines if not is_live(k)]
        if real and made_up:
            raise ConnectorSetupError(
                f"connector '{name}' lists the simulated line '{made_up[0]}' and the live line "
                f"'{real[0]}': made-up results must not land among real ones; use two connectors"
            )
    for key, spec in lines.items():
        for station in spec.line.stations:
            if station.save is None:
                continue
            granted = configs.get(station.save.to)
            if granted is None:
                raise ConnectorSetupError(
                    f"line '{key}' saves through connector '{station.save.to}', which this "
                    "server does not configure"
                )
            if key not in granted.lines:
                raise ConnectorSetupError(
                    f"line '{key}' saves through connector '{station.save.to}', which does not "
                    "list it (connectors: lines)"
                )
