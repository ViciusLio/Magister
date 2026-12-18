"""Lines that a host (the Control Room) can run, discovered from installed packs.

Packs register a callable in the entry point group `magister.lines`. The entry point name is
the line's key; the callable takes no arguments and returns a `LineSpec`. Nothing here knows
about any domain, and nothing here needs the `server` extra.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from .engine import AnyHandler
from .line import LineDef
from .llm import LLMAdapter

LINES_GROUP = "magister.lines"
_KEY = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


@dataclass(frozen=True)
class RunBundle:
    """What one run of a line needs: handlers and model bound to its workspace, initial data."""

    handlers: Mapping[str, AnyHandler]
    llm: LLMAdapter | None
    initial: Mapping[str, Any]


@dataclass(frozen=True)
class LineSpec:
    """A runnable line. `build(workspace)` is called once per run with a new, empty folder.

    A **live variant** (ADR 0010) has `simulated=False` and a `build_live(workspace, adapter)`
    that binds the run to the real model adapter the host built for it (the host, not the
    pack, chooses provider, model, key and spend ledger). Hosts expose a live variant only when
    their configuration opts it in explicitly. The adapter may be a model router (ADR 0023,
    `magister.live.ModelRouter`) that serves the line's per-station models: the pack passes it
    on to the engine unchanged, like any adapter.

    `resume(workspace, adapter)` (ADR 0013) binds handlers and a model again to the existing
    workspace of a run restored after a restart, without preparing any data: a simulated line
    gets `None` and returns its own simulated adapter, a live variant gets the host's adapter
    and must return it. The bundle's `initial` is ignored (the saved initial data is used).
    Lines without it cannot be resumed: their live runs are ended at a restart.

    The live budget (`magister.budget`): a host that gets no run budget for a live variant
    uses the line's worst case, computed with `live_prompt_bytes` (the largest request the
    pack can send), `live_asks_per_run` and `live_json_repairs`; `live_station_prompt_bytes`
    gives a station its own largest request where it differs. The same terms make the
    per-station table a line with parallel groups needs (`magister.budget.station_bounds`,
    ADR 0016); `live_station_json_repairs` gives a station its own repairs (ADR 0028)."""

    name: str
    title: str
    description: str
    line: LineDef
    simulated: bool
    build: Callable[[Path], RunBundle]
    build_live: Callable[[Path, LLMAdapter], RunBundle] | None = None
    resume: Callable[[Path, LLMAdapter | None], RunBundle] | None = None
    live_prompt_bytes: int = 200_000
    live_asks_per_run: int = 1
    live_json_repairs: int = 1
    live_station_prompt_bytes: Mapping[str, int] | None = None
    # ADR 0028: a station's own number of JSON repairs (a prompt agent's `repairs`), where it
    # differs from `live_json_repairs`.
    live_station_json_repairs: Mapping[str, int] | None = None
    # ADR 0028: facts the host records in each run's host data (no secrets), such as the
    # built-ins version and the hashes of the files a YAML line was bound with.
    host_data: Mapping[str, Any] | None = None

    @property
    def live_variant(self) -> bool:
        return self.simulated is not True and callable(self.build_live)


def _printable(text: str) -> str:
    return "".join(ch if ch.isprintable() else "?" for ch in text)[:80]


def discover_lines() -> tuple[dict[str, LineSpec], list[str]]:
    """Load every installed line. Returns the lines by key and the problems found.

    A key registered by more than one entry point, an invalid key, a factory that fails or
    returns something else than a `LineSpec` is skipped and reported, never guessed.
    """
    found: dict[str, list[Any]] = {}
    for ep in entry_points(group=LINES_GROUP):
        found.setdefault(ep.name, []).append(ep)
    lines: dict[str, LineSpec] = {}
    problems: list[str] = []
    for key, eps in sorted(found.items()):
        shown = _printable(key)
        if not _KEY.match(key):
            problems.append(f"line '{shown}': invalid name")
            continue
        if len({ep.value for ep in eps}) > 1:
            problems.append(f"line '{shown}': registered more than once; skipped")
            continue
        try:
            spec = eps[0].load()()
        except Exception as exc:  # a broken pack must not take the host down
            problems.append(f"line '{shown}': failed to load ({type(exc).__name__})")
            continue
        if not isinstance(spec, LineSpec) or spec.name != key:
            problems.append(f"line '{shown}': factory did not return a matching LineSpec")
            continue
        lines[key] = spec
    return lines, problems
