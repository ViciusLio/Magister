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
    FloorGroup,
    FloorHandoff,
    FloorModel,
    FloorOrchestration,
    FloorStation,
    FloorTask,
    FloorWave,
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
# How a station's attempt ends, and what the floor shows once it has.
ENDED = {"station.finished": "done", "station.failed": "refused", "station.cancelled": "cancelled"}
# A run that is over: nothing in it is at work or queued any more.
RUN_OVER = frozenset({"completed", "failed", "rejected", "ended", "interrupted", "unreadable"})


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


# Parallel stations inside a run (ADR 0016, section 4). A member station carries
# `parallel: <group>` in the line and on its `station.started` / `station.finished`; the engine
# writes `parallel.started` (group, stations, max_parallel, shares_usd) and `parallel.joined`
# (group, outcome, finished, cancelled, not_started, failed), and `station.cancelled` (station,
# reason) for a branch it stops. Lines without groups are sequential and drawn as before.


def line_groups(line: Any) -> dict[str, str]:
    """Station id -> parallel group, from the line definition's `parallel` field."""
    groups: dict[str, str] = {}
    for st in getattr(line, "stations", ()) or ():
        group = _str(getattr(st, "parallel", None))
        if group:
            groups[st.id] = group
    return groups


def line_orchestrations(line: Any) -> dict[str, dict[str, int]]:
    """Master station id -> its bounds (max_rounds, max_tasks, max_workers), from the line."""
    out: dict[str, dict[str, int]] = {}
    for st in getattr(line, "stations", ()) or ():
        orch = getattr(st, "orchestrates", None)
        if orch is not None:
            out[st.id] = {
                "max_rounds": orch.max_rounds,
                "max_tasks": orch.max_tasks,
                "max_workers": orch.max_workers,
            }
    return out


# An orchestration (ADR 0025): a worker's records name the master as `station` and carry
# `worker: {kind, task, round}`; a wave is a parallel step whose group is `<master>:r<round>`
# and whose `parallel.started` lists `tasks`. The supervisor's task is `r<round>`.
TASK_ENDED = {
    "station.finished": "done",
    "station.failed": "refused",
    "station.cancelled": "cancelled",
}


def _worker(d: Mapping[str, Any]) -> Mapping[str, Any] | None:
    w = d.get("worker")
    return w if isinstance(w, dict) and isinstance(w.get("task"), str) else None


def build_orchestrations(
    records: Sequence[AuditRecord], bounds: Mapping[str, Mapping[str, int]] | None = None
) -> list[FloorOrchestration]:
    """Each master of the run with the waves of its latest orchestration, from the records."""
    bounds = bounds or {}
    orchs: dict[str, FloorOrchestration] = {}
    tasks: dict[tuple[str, str], FloorTask] = {}

    def orch(station: str) -> FloorOrchestration:
        if station not in orchs:
            b = bounds.get(station, {})
            orchs[station] = FloorOrchestration(
                station=station,
                orchestration=0,
                round=0,
                max_rounds=b.get("max_rounds"),
                max_tasks=b.get("max_tasks"),
                max_workers=b.get("max_workers"),
            )
        return orchs[station]

    def wave(o: FloorOrchestration, rnd: int) -> FloorWave | None:
        return next((w for w in o.waves if w.round == rnd), None)

    for r in records:
        d = _data(r)
        sid = _str(d.get("station"))
        w = _worker(d)
        if r.type == "station.started" and sid and w is None and sid in bounds:
            o = orch(sid)  # the master starts an orchestration (again after a send-back)
            o.orchestration += 1
            o.round, o.tasks, o.messages, o.refused, o.waves = 0, 0, 0, None, []
            for key in [k for k in tasks if k[0] == sid]:
                del tasks[key]
        elif r.type == "orchestration.round_started" and sid:
            o = orch(sid)
            rnd = d.get("round")
            o.round = rnd if isinstance(rnd, int) else o.round
        elif r.type == "orchestration.refused" and sid:
            orch(sid).refused = _str(d.get("code")) or "refused"
        elif r.type == "message.sent":
            master = _str(d.get("from")) or ""
            for name in (master.split(":", 1)[-1], (_str(d.get("message")) or "").split(":")[0]):
                if name in orchs:
                    orchs[name].messages += 1
                    break
        elif r.type == "parallel.started" and isinstance(d.get("tasks"), list):
            group = _str(d.get("group")) or ""
            master, _, rtag = group.rpartition(":r")
            if not master or not rtag.isdigit():
                continue
            o, rnd = orch(master), int(rtag)
            ids = _ids(d.get("tasks"))
            wv = wave(o, rnd)
            if wv is None:
                wv = FloorWave(round=rnd, group=group, tasks=[])
                o.waves.append(wv)
            for tid in ids:
                task = FloorTask(task=tid, kind="?", round=rnd, state="queued")
                tasks[(master, tid)] = task
                wv.tasks.append(task)
            o.tasks = sum(1 for k, t in tasks.items() if k[0] == master and not t.supervisor)
        elif r.type == "parallel.joined":
            group = _str(d.get("group")) or ""
            master, _, rtag = group.rpartition(":r")
            if master in orchs and rtag.isdigit():
                wv = wave(orchs[master], int(rtag))
                if wv is not None:
                    wv.outcome = _str(d.get("outcome"))
        elif r.type == "orchestration.round_ended" and sid in orchs:
            rnd = d.get("round")
            wv = wave(orchs[sid], rnd) if isinstance(rnd, int) else None
            if wv is not None and wv.supervisor is not None:
                wv.verdict = "missing" if d.get("verdict_missing") else "written"
        elif w is not None and sid:
            kind, tid = _str(w.get("kind")) or "?", str(w["task"])
            w_round = w.get("round")
            rnd = w_round if isinstance(w_round, int) else 0
            found = tasks.get((sid, tid))
            if found is None:  # the supervisor (task r<round>), never in a wave's task list
                found = FloorTask(task=tid, kind=kind, round=rnd, state="queued", supervisor=True)
                tasks[(sid, tid)] = found
                wv = wave(orch(sid), rnd)
                if wv is not None:
                    wv.supervisor = found
            task = found
            task.kind = kind
            if r.type == "station.started":
                task.state = "working"
            elif r.type in TASK_ENDED:
                task.state = TASK_ENDED[r.type]
            elif r.type in ("llm.call", "llm.call_failed"):
                cost = d.get("cost_usd") if r.type == "llm.call" else d.get("charged_usd")
                task.cost_usd = round(task.cost_usd + float(cost or 0), 8)
                if r.type == "llm.call":
                    task.calls += 1
                    task.model = _str(d.get("model")) or task.model
        if r.type == "message.sent" and d.get("kind") == "question":
            asked = _str(d.get("task"))
            for (owner, task_id), waiting in tasks.items():
                if task_id == asked and owner in orchs:
                    waiting.state = "question"
    return list(orchs.values())


def _ids(value: Any) -> list[str]:
    return [v for v in value if isinstance(v, str) and v] if isinstance(value, list) else []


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
    orchestrations: Mapping[str, Mapping[str, int]] | None = None,
) -> Floor:
    """The run as a factory floor, from its story and audit records. A station whose latest
    `station.started` has no `station.finished`, `station.failed` or `station.cancelled` after it
    is at work now: with parallel stations (ADR 0016) several are, and each is lit. A member of
    a group that has not started yet is queued. Model calls are attributed by their `station`
    field, never by their position in the chain (branches interleave)."""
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
    end_type: dict[str, str] = {}
    cancelled: dict[str, str] = {}  # station -> reason, for its latest attempt
    group_info: dict[str, FloorGroup] = {}
    group_started_at: dict[str, int] = {}  # station -> seq of its group's latest start
    queued_after_join: set[str] = set()
    for r in records:
        d = _data(r)
        sid = _str(d.get("station"))
        if _worker(d) is not None and r.type != "llm.call":
            continue  # a worker of an orchestration: drawn in its wave; its calls count for
            # its master, as in the story
        if r.type == "parallel.started" and isinstance(d.get("tasks"), list):
            continue  # a wave of an orchestration (ADR 0025), not a group of the line
        if r.type == "parallel.joined" and _str(d.get("group")) not in group_info:
            continue
        if r.type == "parallel.started":
            group = _str(d.get("group"))
            if group:
                members = _ids(d.get("stations"))
                max_parallel = d.get("max_parallel")
                group_info[group] = FloorGroup(
                    group=group,
                    stations=members,
                    max_parallel=max_parallel if isinstance(max_parallel, int) else None,
                )
                for member in members:
                    group_of.setdefault(member, group)
                    group_started_at[member] = r.seq
                    queued_after_join.discard(member)
            continue
        if r.type == "parallel.joined":
            group = _str(d.get("group"))
            if group and group in group_info:
                group_info[group] = group_info[group].model_copy(
                    update={"outcome": _str(d.get("outcome")), "failed": _str(d.get("failed"))}
                )
            # Not started (behind max_parallel when the Andon was pulled): they run when the
            # Andon is released, so they stay queued.
            queued_after_join.update(_ids(d.get("not_started")))
            continue
        if r.type in ENDED and sid:
            last_end[sid] = r.seq
            end_type[sid] = r.type
            if r.type == "station.cancelled":
                cancelled[sid] = _str(d.get("reason")) or "cancelled"
        if r.type == "station.started" and sid:
            group = _str(d.get("parallel"))
            if group:
                group_of.setdefault(sid, group)
            cancelled.pop(sid, None)
            queued_after_join.discard(sid)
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
        live = run.status not in RUN_OVER
        in_flight = st.id in last_start and last_start[st.id] > last_end.get(st.id, -1)
        # A member whose group started after its own latest start (or that never started).
        waiting_in_group = (
            st.id in group_started_at and last_start.get(st.id, -1) < (group_started_at[st.id])
        )
        if st.kind != "gate" and in_flight and run.status == "running":
            floor_state, current = "working", True
        elif st.id in last_end and not in_flight and floor_state == "working":
            # The records say this attempt ended: with parallel branches the story's single
            # "running" station can be one that has already finished, failed or been cancelled.
            floor_state, current = ENDED[end_type[st.id]], False
        elif st.id in cancelled and not in_flight:
            floor_state, current = "cancelled", False
        elif live and (st.id in queued_after_join or (waiting_in_group and not in_flight)):
            floor_state, current = "queued", False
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
                cancelled=cancelled.get(st.id) if floor_state == "cancelled" else None,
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
    orchs = build_orchestrations(records, orchestrations)
    live = run.status not in RUN_OVER
    if not live:  # a run that is over: nothing in it is at work any more
        for o in orchs:
            for wv in o.waves:
                for task in [*wv.tasks, *([wv.supervisor] if wv.supervisor else [])]:
                    if task.state in ("working", "queued"):
                        task.state = "stopped"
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
        groups=list(group_info.values()),
        agents_working=sum(1 for s in stations if s.floor_state == "working" and s.kind in AI_KINDS)
        + sum(
            1
            for o in orchs
            for wv in o.waves
            for task in [*wv.tasks, *([wv.supervisor] if wv.supervisor else [])]
            if task.state == "working"
        ),
        orchestrations=orchs,
    )


def workers(floor: Floor) -> list[FloorWorker]:
    """Who is at work in this run right now: the working station (several, when a parallel
    group runs, or the workers of an orchestration's wave), or the gate waiting for a person."""
    tasks = [
        FloorWorker(
            run_id=floor.run_id,
            line=floor.line,
            line_title=floor.line_title,
            station=f"{o.station}/{task.kind}/{task.task}",
            kind="inspector" if task.supervisor else "agent",
            floor_state="working",
            model=FloorModel(provider=None, model=task.model, tier=task.kind),
            group=wv.group,
        )
        for o in floor.orchestrations
        for wv in o.waves
        for task in [*wv.tasks, *([wv.supervisor] if wv.supervisor else [])]
        if task.state == "working"
    ]
    return tasks + [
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


__all__ = [
    "ROLE",
    "build_floor",
    "build_orchestrations",
    "lanes",
    "line_groups",
    "line_orchestrations",
    "workers",
]
