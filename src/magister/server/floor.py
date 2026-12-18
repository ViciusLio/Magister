"""The factory floor: a run drawn as a line of work places, and everyone at work right now.

A presentation layer only, like the rest of the visual views (ADR 0020). Every card is built
from the audit records and the line definition through the run story (`story.py`): which
model served a station comes from its `llm.call` records, or from the `model_routing` that
`run.started` recorded (ADR 0023); what it produced from the `artifact.*` records of its latest
attempt; who decided a gate from `gate.decided` (people only). No new engine data.

Stations of one run work one after another (the engine runs them in sequence); "at work now"
counts several runs working at the same time. Nothing here suggests otherwise.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..audit import AuditRecord
from .guide import UseCase
from .visual_models import (
    Floor,
    FloorArtifact,
    FloorHandoff,
    FloorModel,
    FloorStation,
    FloorWorker,
    RunStory,
    StationState,
)

AI_KINDS = ("agent", "inspector")
ROLE: dict[str, dict[str, str]] = {
    "en": {
        "agent": "AI agent: it reads its inputs and writes a draft that people check at the next "
        "gate.",
        "inspector": "AI inspector: it checks the work and advises the person at the next gate; "
        "it decides nothing.",
        "tool": "Plain code, no AI: a fixed, repeatable step.",
        "tool_write": "Plain code, no AI: it writes to the outside world, only work people "
        "approved.",
        "gate": "A person decides here: approve, reject with a note, or edit.",
    },
    "it": {
        "agent": "Agente IA: legge i suoi input e scrive una bozza che le persone controllano al "
        "gate successivo.",
        "inspector": "Ispettore IA: controlla il lavoro e consiglia chi decide al gate "
        "successivo; non decide nulla.",
        "tool": "Codice semplice, niente IA: un passo fisso e ripetibile.",
        "tool_write": "Codice semplice, niente IA: scrive verso l'esterno, solo lavoro approvato "
        "dalle persone.",
        "gate": "Qui decide una persona: approva, respinge con una nota, o modifica.",
    },
}
FLOOR_STATE = {
    "pending": "idle",
    "running": "working",
    "done": "done",
    "approved": "done",
    "waiting": "deciding",
    "rejected": "refused",
    "failed": "refused",
    "stopped": "stopped",
}


def _data(r: AuditRecord) -> Mapping[str, Any]:
    return r.data if isinstance(r.data, dict) else {}


def _role(st: StationState, use_case: UseCase | None, lang: str) -> str:
    lang = lang if lang in ROLE else "en"
    if use_case is not None:
        for table in (use_case.roles, use_case.gates):
            text = (table.get(lang) or {}).get(st.id) or (table.get("en") or {}).get(st.id)
            if text:
                return text
    key = st.kind
    if st.kind == "tool" and st.side_effect in ("write", "external"):
        key = "tool_write"
    return ROLE[lang].get(key, ROLE[lang]["tool"])


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


# Where a station's parallel group can come from (ADR 0016, parallel stations inside a run): the
# line definition's `parallel` field, or the group its `station.started` record names. Lines
# without either are sequential and drawn as before.
GROUP_KEYS = ("parallel", "group")


def line_groups(line: Any) -> dict[str, str]:
    """Station id -> parallel group, from a line definition that declares groups."""
    groups: dict[str, str] = {}
    for st in getattr(line, "stations", ()) or ():
        for key in GROUP_KEYS:
            group = _str(getattr(st, key, None))
            if group:
                groups[st.id] = group
                break
    return groups


def lanes(stations: Sequence[FloorStation]) -> list[list[str]]:
    """The floor's rows, in line order: neighbours of one parallel group share a row (they
    work at the same time); every other station has a row of its own."""
    rows: list[list[str]] = []
    previous: str | None = None
    for st in stations:
        if st.group is not None and st.group == previous and rows:
            rows[-1].append(st.id)
        else:
            rows.append([st.id])
        previous = st.group
    return rows


def build_floor(
    story: RunStory,
    records: Sequence[AuditRecord],
    *,
    use_case: UseCase | None,
    lang: str,
    detail: bool,
    groups: Mapping[str, str] | None = None,
) -> Floor:
    """The run as a factory floor, from its story and audit records. A station whose latest
    `station.started` has no `station.finished` or `station.failed` after it is at work now: with
    parallel stations (ADR 0016) several are, and each is lit."""
    run = story.run
    group_of: dict[str, str] = dict(groups or {})
    started = next((r for r in records if r.type == "run.started"), None)
    routing_raw = _data(started).get("model_routing") if started is not None else None
    routing: Mapping[str, Any] = routing_raw if isinstance(routing_raw, dict) else {}
    # The latest attempt of each station: its start, what it consumed, what it produced.
    last_start: dict[str, int] = {}
    received: dict[str, list[str]] = {}
    calls: dict[str, list[Mapping[str, Any]]] = {}
    last_end: dict[str, int] = {}
    for r in records:
        d = _data(r)
        sid = _str(d.get("station"))
        if r.type in ("station.finished", "station.failed") and sid:
            last_end[sid] = r.seq
        if r.type == "station.started" and sid:
            for key in GROUP_KEYS:
                if _str(d.get(key)):
                    group_of.setdefault(sid, str(d.get(key)))
                    break
            last_start[sid] = r.seq
            consumed = d.get("consumed")
            received[sid] = (
                [c for c in consumed if isinstance(c, str)] if isinstance(consumed, list) else []
            )
            calls[sid] = []
        elif r.type == "llm.call" and sid:
            calls.setdefault(sid, []).append(d)
    produced: dict[str, list[FloorArtifact]] = {}
    for r in records:
        if r.type not in ("artifact.proposed", "artifact.released"):
            continue
        sid = r.actor.split(":", 1)[1] if ":" in r.actor else ""
        if not sid or r.seq < last_start.get(sid, 0):
            continue
        d = _data(r)
        aid = _str(d.get("artifact"))
        if aid:
            produced.setdefault(sid, []).append(
                FloorArtifact(id=aid, sha256=_str(d.get("content_sha256")))
            )
    rounds = {g.gate: g.rounds[-1] for g in story.gates if g.rounds}
    stations: list[FloorStation] = []
    for st in story.stations:
        model: FloorModel | None = None
        if st.kind in AI_KINDS:
            found = routing.get(st.id)
            route: Mapping[str, Any] = found if isinstance(found, dict) else {}
            ref = _str(route.get("model_ref"))
            tier = ref if ref else "default"
            made = calls.get(st.id) or []
            if made:
                provider, name = _str(made[-1].get("provider")), _str(made[-1].get("model"))
            elif route:
                provider, name = _str(route.get("provider")), _str(route.get("model"))
            elif run.model_simulated:
                provider, name = "simulated", None
            else:
                provider, name = run.model_provider, run.model_name
            model = FloorModel(provider=provider, model=name, tier=tier)
        made = calls.get(st.id) or []
        last = rounds.get(st.id) if st.kind == "gate" else None
        floor_state = FLOOR_STATE.get(st.state, "idle")
        current = st.current
        in_flight = st.id in last_start and last_start[st.id] > last_end.get(st.id, -1)
        if st.kind != "gate" and in_flight and run.status == "running":
            floor_state, current = "working", True
        stations.append(
            FloorStation(
                id=st.id,
                kind=st.kind,
                side_effect=st.side_effect,
                role=_role(st, use_case, lang),
                state=st.state,
                floor_state=floor_state,
                current=current,
                group=group_of.get(st.id),
                attempts=st.attempts,
                model=model,
                inputs=list(st.inputs if st.kind != "gate" else st.reviews),
                received=received.get(st.id, []),
                produced=produced.get(st.id, []),
                calls=st.calls,
                tokens_in=sum(int(c.get("tokens_in") or 0) for c in made),
                tokens_out=sum(int(c.get("tokens_out") or 0) for c in made),
                cost_usd=st.cost_usd,
                decided_by=(last.by if detail else None) if last is not None else None,
                decision=last.decision if last is not None else None,
            )
        )
    by_id = {s.id: s for s in stations}
    handoffs = [
        FloorHandoff(
            source=src,
            target=s.id,
            artifacts=[a.id for a in by_id[src].produced] if src in by_id else [],
        )
        for s in stations
        for src in s.inputs
    ]
    return Floor(
        run_id=run.id,
        line=run.line,
        line_title=run.line_title,
        status=run.status,
        current=story.current,
        version=story.version,
        stations=stations,
        handoffs=handoffs,
        lanes=lanes(stations),
        agents_working=sum(
            1 for s in stations if s.floor_state == "working" and s.kind in AI_KINDS
        ),
    )


def workers(floor: Floor) -> list[FloorWorker]:
    """Who is at work in this run right now: the working station (several, when a parallel
    group runs), or the gate waiting for a person."""
    return [
        FloorWorker(
            run_id=floor.run_id,
            line=floor.line,
            line_title=floor.line_title,
            station=st.id,
            kind=st.kind,
            floor_state=st.floor_state,
            model=st.model,
            group=st.group,
        )
        for st in floor.stations
        if st.current and st.floor_state in ("working", "deciding")
    ]


__all__ = ["ROLE", "build_floor", "lanes", "line_groups", "workers"]
