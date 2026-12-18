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


def build_floor(
    story: RunStory,
    records: Sequence[AuditRecord],
    *,
    use_case: UseCase | None,
    lang: str,
    detail: bool,
) -> Floor:
    """The run as a factory floor, from its story and audit records."""
    run = story.run
    started = next((r for r in records if r.type == "run.started"), None)
    routing_raw = _data(started).get("model_routing") if started is not None else None
    routing: Mapping[str, Any] = routing_raw if isinstance(routing_raw, dict) else {}
    # The latest attempt of each station: its start, what it consumed, what it produced.
    last_start: dict[str, int] = {}
    received: dict[str, list[str]] = {}
    calls: dict[str, list[Mapping[str, Any]]] = {}
    for r in records:
        d = _data(r)
        sid = _str(d.get("station"))
        if r.type == "station.started" and sid:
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
        stations.append(
            FloorStation(
                id=st.id,
                kind=st.kind,
                side_effect=st.side_effect,
                role=_role(st, use_case, lang),
                state=st.state,
                floor_state=FLOOR_STATE.get(st.state, "idle"),
                current=st.current,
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
    )


def worker(floor: Floor) -> FloorWorker | None:
    """Who is at work in this run right now: the working station, or the waiting gate."""
    for st in floor.stations:
        if st.current and st.floor_state in ("working", "deciding"):
            return FloorWorker(
                run_id=floor.run_id,
                line=floor.line,
                line_title=floor.line_title,
                station=st.id,
                kind=st.kind,
                floor_state=st.floor_state,
                model=st.model,
            )
    return None


__all__ = ["ROLE", "build_floor", "worker"]
