"""Visual views of the Control Room: overview, run story, audit viewer, costs, comparison and
a static run report. Read only: every endpoint is a GET, nothing here calls an engine action.

Built only from what the engine already records (the audit chain, the run state, the spend
in `llm.call` records). Mounted by `create_app` next to the v1 API; the page is
`/visual` (static files `visual.*`), so the existing page and its API are untouched.

Who may read what:
- every endpoint needs an authenticated principal (cookie session or Bearer token), exactly
  like the rest of the API (ADR 0006): reading runs and their chains is open to every
  authenticated principal;
- record payloads (the `data` of audit records) and free text in the narration (rejection
  notes, error messages, Andon reasons) are shown only to people with a role
  (`may_read_payloads`). Agent and system tokens get the structure (types, actors, stations,
  hashes, verification) without payloads. This is a rule of these views only and stricter
  than the v1 API, which still returns payloads to every principal (ADR 0006, open
  question 2).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, FastAPI, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from ..audit import AuditRecord
from ..errors import MagisterError
from ..line import LineDef
from ..principals import Permission, Principal, PrincipalKind
from .app import STATIC, ApiError, Auth, RunId, _state
from .demo import demo_mode, loopback_client
from .floor import build_floor, line_groups, workers
from .guide import (
    CoachInput,
    UseCase,
    coach,
    discover_use_cases,
    failing_check,
    scenario_progress,
    use_case_for,
)
from .models import RunSummary
from .nocache import NO_CACHE
from .report import render_report
from .room import ControlRoom, NotFound, well_formed
from .story import build_story, narrate_all, steps, stopped_by, stopped_kind
from .visual_models import (
    AuditEntry,
    AuditView,
    BurnPoint,
    Coach,
    CompareView,
    CostItem,
    CostsView,
    DemoPersonas,
    DemoStatus,
    Divergence,
    Floor,
    FloorNow,
    GateWaiting,
    Overview,
    Persona,
    RunCost,
    RunStory,
    RunVerification,
    Scenarios,
    StatusCount,
    UseCases,
)

log = logging.getLogger("magister.server")
VERIFY_NEWEST = 20  # the overview verifies the newest runs' chains on every refresh
MAX_AUDIT_PAGE = 500
Lang = Annotated[str, Query(pattern=r"^(en|it)$")]


def may_read_payloads(principal: Principal) -> bool:
    """People with a role read record payloads and free text in these views; agent and
    system tokens do not. One place, so a later read policy (ADR 0006, open question 2)
    changes it here."""
    return principal.kind is PrincipalKind.HUMAN and principal.role is not None


# ------------------------------------------------------------------- lookups
def _records(room: ControlRoom, run_id: str) -> list[AuditRecord]:
    try:
        records = room.store.records(run_id)
    except (ValueError, TypeError, KeyError):
        raise MagisterError("the audit chain of this run is unreadable; verify it") from None
    if not all(well_formed(r) for r in records):
        raise MagisterError("the audit chain of this run is unreadable; verify it")
    return records


def _line_for(room: ControlRoom, run_id: str, records: Sequence[AuditRecord]) -> LineDef | None:
    """The run's line definition: the live run's own, or an installed line with exactly the
    fingerprint the chain recorded. Otherwise None (stations are rebuilt from the records)."""
    with room._lock:
        run = room._runs.get(run_id)
    if run is not None:
        return run.line
    if not records:
        return None
    first = records[0].data
    name, fingerprint = first.get("line"), first.get("line_sha256")
    for spec in room.lines.values():
        if spec.line.name == name and spec.line.fingerprint() == fingerprint:
            return spec.line
    return None


def _summary(room: ControlRoom, run_id: str, records: list[AuditRecord]) -> RunSummary:
    with room._lock:
        run = room._runs.get(run_id)
    if run is not None:
        return room.summary(run)
    if not records:
        raise NotFound(f"no run '{run_id}'")
    return room._history_summary(run_id, records)


def withhold_free_text(summary: RunSummary) -> RunSummary:
    """A run summary for a reader who may not read free text (agent and system tokens): the
    Andon reason and the end reason, which can repeat it or an error message, are withheld
    (ADR 0020, decision 5, confirmed by the Architect on 2026-12-17)."""
    andon = summary.andon
    return summary.model_copy(
        update={
            "andon": andon.model_copy(update={"reason": ""}) if andon is not None else None,
            "end_reason": None,
        }
    )


def story_for(room: ControlRoom, run_id: str, *, lang: str, detail: bool) -> RunStory:
    if room.is_control(run_id):
        raise NotFound(f"'{run_id}' is the engine's control chain, not a run")
    records = _records(room, run_id)
    summary = _summary(room, run_id, records)
    if not detail:
        summary = withhold_free_text(summary)
    if summary.status == "unreadable":  # nothing read from a chain that does not verify
        records = []
    return build_story(
        summary, records, line=_line_for(room, run_id, records), lang=lang, detail=detail
    )


def _parse_ts(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        parsed = datetime.fromisoformat(ts)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _spend(record: AuditRecord) -> float:
    key = "cost_usd" if record.type == "llm.call" else "charged_usd"
    value = record.data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


# ---------------------------------------------------------------- FinOps adapter
class CostInsights:
    """Extra per-run cost metrics from the FinOps module (`magister.finops`, PR #23) when it
    is installed; without it every method returns None and the view shows audit spend only."""

    def __init__(self, key: bytes) -> None:
        self._key = key
        try:
            from .. import finops  # type: ignore[attr-defined,unused-ignore]
        except ImportError:
            self._analyse: Any = None
        else:
            self._analyse = getattr(finops, "analyse_run", None)

    @property
    def available(self) -> bool:
        return self._analyse is not None

    def run(self, records: Sequence[AuditRecord]) -> dict[str, Any]:
        if self._analyse is None or not records:
            return {}
        try:
            stats = self._analyse(records, key=self._key)
        except Exception as exc:  # an adapter problem never breaks the view
            log.warning("finops metrics unavailable (%s)", type(exc).__name__)
            return {}
        if stats is None or not getattr(stats, "trusted", False):
            return {}
        outcome = getattr(stats, "outcome", None)
        return {
            "first_pass_rate": getattr(outcome, "first_pass_rate", None),
            "rework_usd": getattr(outcome, "rework_usd", None),
            "reconciles": getattr(stats, "reconciles", None),
        }


# -------------------------------------------------------------------- builders
def overview(room: ControlRoom, now: datetime | None = None, *, detail: bool = True) -> Overview:
    now = now or datetime.now(timezone.utc)
    summaries = room.summaries()
    counts: dict[str, int] = {}
    for s in summaries:
        counts[s.status] = counts.get(s.status, 0) + 1
    waiting: list[GateWaiting] = []
    for run in room.live_runs():
        gate = run.pending_gate
        if gate is None or run.andon is not None or room.global_andon() is not None:
            continue  # stopped by the Andon: the engine refuses decisions until it is released
        since = None
        for r in reversed(run.audit.records()):
            if r.type == "gate.requested" and r.data.get("request") == gate.id:
                since = r.ts
                break
        started = _parse_ts(since)
        summary = room.summary(run)
        waiting.append(
            GateWaiting(
                run_id=run.id,
                line_title=summary.line_title,
                gate_id=gate.gate_id,
                since=since,
                age_seconds=round((now - started).total_seconds(), 1) if started else None,
            )
        )
    waiting.sort(key=lambda g: -(g.age_seconds or 0))
    today = now.date()
    spend_today = 0.0
    for s in summaries:
        if s.status == "unreadable":
            continue  # nothing is read from a chain that does not verify
        try:
            records = room.store.records(s.id)
        except (ValueError, TypeError, KeyError):
            continue
        for r in records:
            if r.type in ("llm.call", "llm.call_failed") and well_formed(r):
                ts = _parse_ts(r.ts)
                if ts is not None and ts.date() == today:
                    spend_today += _spend(r)
    started_today = [
        s
        for s in summaries
        if (_parse_ts(s.started_at) or datetime.min.replace(tzinfo=timezone.utc)).date() == today
    ]
    budgets = [s.budget_usd for s in started_today if s.budget_usd]
    readable = [s for s in summaries if s.status != "unreadable"]
    verification = [
        RunVerification(
            run_id=s.id,
            line_title=s.line_title,
            status=s.status,
            model_simulated=s.model_simulated,
            people_simulated=s.people_simulated,
            provenance_declared=s.provenance_declared,
            model_provider=s.model_provider,
            model_name=s.model_name,
            verify=room.verify(s.id) if i < VERIFY_NEWEST else None,
            demo=s.demo,
            simulated_decisions=s.simulated_decisions,
        )
        for i, s in enumerate(summaries)
    ]
    andon = room.global_andon()
    if andon is not None and not detail:  # agents never see Andon reasons
        andon = andon.model_copy(update={"reason": ""})
    return Overview(
        lines=list(room.lines),
        line_titles=[spec.title for spec in room.lines.values()],
        runs_total=len(summaries),
        by_status=[
            StatusCount(status=k, count=v) for k, v in sorted(counts.items(), key=lambda kv: -kv[1])
        ],
        gates_waiting=waiting,
        global_andon=andon,
        runs_stopped=[s.id for s in summaries if s.andon is not None],
        spend_today_usd=round(spend_today, 8),
        budget_today_usd=round(sum(budgets), 8) if budgets else None,
        runs_today=len(started_today),
        model_runs_simulated=sum(1 for s in readable if s.model_simulated),
        model_runs_live=sum(1 for s in readable if not s.model_simulated),
        provenance_undeclared=sum(1 for s in readable if not s.provenance_declared),
        verification=verification,
        verified_newest=min(VERIFY_NEWEST, len(summaries)),
        now=now.isoformat(),
    )


def audit_view(
    room: ControlRoom,
    run_id: str,
    *,
    principal: Principal,
    types: tuple[str, ...],
    offset: int,
    limit: int,
    lang: str,
) -> AuditView:
    verify = room.verify(run_id)  # 404 for an unknown chain
    records = _records(room, run_id)
    if not verify.ok:
        # A chain that does not verify: show the verification result, not its contents.
        records = []
    detail = may_read_payloads(principal)
    narration = {
        n.seq: n.text
        for n in narrate_all(
            records, line=_line_for(room, run_id, records), lang=lang, detail=detail
        )
    }
    selected = [r for r in records if not types or r.type.startswith(types)]
    offset = max(0, offset)
    page = selected[offset : offset + max(1, min(limit, MAX_AUDIT_PAGE))]
    following = offset + len(page)
    first = records[0] if records and records[0].type == "run.started" else None
    return AuditView(
        run_id=run_id,
        demo=first is not None and first.data.get("demo") is True,
        verify=verify,
        payloads_visible=detail,
        types=sorted({r.type for r in records}),
        total=len(selected),
        offset=offset,
        next_offset=following if following < len(selected) else None,
        entries=[
            AuditEntry(
                seq=r.seq,
                ts=r.ts,
                type=r.type,
                actor=r.actor,
                simulated=r.simulated,
                prev_hash=r.prev_hash,
                hash=r.hash,
                data=dict(r.data) if detail else None,
                text=narration.get(r.seq, r.type),
            )
            for r in page
        ],
    )


def costs_view(room: ControlRoom, run_id: str | None) -> CostsView:
    insights = CostInsights(room._key)
    runs: list[RunCost] = []
    stations: dict[str, CostItem] = {}
    models: dict[str, CostItem] = {}
    burn: list[BurnPoint] = []
    burn_run: str | None = None
    burn_budget: float | None = None
    for s in room.summaries():
        if s.status == "unreadable":
            continue
        try:
            records = _records(room, s.id)
        except MagisterError:
            continue
        runs.append(
            RunCost(
                run_id=s.id,
                line_title=s.line_title,
                status=s.status,
                model_simulated=s.model_simulated,
                cost_usd=s.cost_usd,
                budget_usd=s.budget_usd,
                demo=s.demo,
                **insights.run(records),
            )
        )
        if run_id is not None and s.id != run_id:
            continue
        spent = 0.0
        points: list[BurnPoint] = []
        for r in records:
            if r.type not in ("llm.call", "llm.call_failed"):
                continue
            usd = _spend(r)
            station = str(r.data.get("station")) if isinstance(r.data.get("station"), str) else "?"
            model = str(r.data.get("model")) if isinstance(r.data.get("model"), str) else "?"
            key_station = station if run_id is not None else f"{s.line}/{station}"
            for key, table in ((key_station, stations), (str(model), models)):
                item = table.setdefault(key, CostItem(key=key, calls=0, tokens=0, cost_usd=0.0))
                item.cost_usd = round(item.cost_usd + usd, 8)
                if r.type == "llm.call":
                    item.calls += 1
                    item.tokens += int(
                        float(r.data.get("tokens_in") or 0) + float(r.data.get("tokens_out") or 0)
                    )
            spent = round(spent + usd, 8)
            points.append(BurnPoint(seq=r.seq, ts=r.ts, cost_usd=spent))
        if burn_run is None and (points or s.id == run_id):  # newest run with spend
            burn, burn_run, burn_budget = points, s.id, s.budget_usd
    if run_id is not None and burn_run is None:
        raise NotFound(f"no run '{run_id}'")
    order = sorted(stations.values(), key=lambda c: -c.cost_usd)
    return CostsView(
        runs=runs,
        stations=order,
        models=sorted(models.values(), key=lambda c: -c.cost_usd),
        total_usd=round(sum(r.cost_usd for r in runs), 8),
        burn_run=burn_run,
        burn=burn,
        burn_budget_usd=burn_budget,
        finops=insights.available,
    )


def compare_view(room: ControlRoom, a: str, b: str, *, lang: str, detail: bool) -> CompareView:
    sa = story_for(room, a, lang=lang, detail=detail)
    sb = story_for(room, b, lang=lang, detail=detail)
    pa, pb = steps(sa), steps(sb)
    first: int | None = None
    for i in range(max(len(pa), len(pb))):
        if i >= len(pa) or i >= len(pb) or pa[i] != pb[i]:
            first = i
            break
    return CompareView(
        a=sa,
        b=sb,
        same_line=sa.run.line == sb.run.line,
        divergence=Divergence(
            step=first,
            a_step=pa[first] if first is not None and first < len(pa) else None,
            b_step=pb[first] if first is not None and first < len(pb) else None,
            a_outcome=sa.run.status,
            b_outcome=sb.run.status,
            a_stopped_by=stopped_by(sa, lang),
            b_stopped_by=stopped_by(sb, lang),
            a_stopped_kind=stopped_kind(sa),
            b_stopped_kind=stopped_kind(sb),
        ),
    )


# ------------------------------------------------------------------ guided demo
def _directory(room: ControlRoom) -> dict[str, Principal]:
    return dict(getattr(room.engine, "_directory", None) or {})


def use_cases_view(room: ControlRoom, cases: Sequence[UseCase], lang: str) -> UseCases:
    hosted = sorted(room.lines)
    described = {k for c in cases for k in c.lines}
    return UseCases(
        cards=[c.card(lang, hosted) for c in cases],
        lines_without_card=[k for k in hosted if k not in described],
    )


def coach_for(
    room: ControlRoom,
    run_id: str,
    viewer: Principal,
    cases: Sequence[UseCase],
    *,
    lang: str,
    now: datetime | None = None,
) -> Coach:
    """The coach for one run and one viewer, from the same story the page shows."""
    story = story_for(room, run_id, lang=lang, detail=may_read_payloads(viewer))
    records = [] if story.run.status == "unreadable" else _records(room, run_id)
    line = _line_for(room, run_id, records)
    editors: set[str] = set()
    if story.current is not None:
        under_review = {
            a
            for g in story.gates
            if g.gate == story.current and g.rounds
            for a in g.rounds[-1].artifacts
        }
        editors = {
            r.actor
            for r in records
            if r.type == "artifact.edited" and r.data.get("artifact") in under_review
        }
    since = _parse_ts(story.waiting_since)
    now = now or datetime.now(timezone.utc)
    failed = next((r for r in reversed(records) if r.type == "station.failed"), None)
    return coach(
        CoachInput(
            story=story,
            sod=line.separation_of_duties if line is not None else True,
            directory=_directory(room),
            viewer=viewer,
            editors=frozenset(editors),
            global_andon=room.global_andon() is not None,
            andon_tried=any(r.type == "andon.pulled" for r in records),
            use_case=use_case_for(cases, story.run.line),
            age_seconds=(now - since).total_seconds() if since else None,
            checks=_failing_checks(room, run_id, story) if may_read_payloads(viewer) else {},
            failed_error=(
                str(failed.data.get("error") or "")
                if failed is not None and isinstance(failed.data, dict)
                else None
            ),
            failed_type=(
                str(failed.data.get("error_type") or "")
                if failed is not None and isinstance(failed.data, dict)
                else None
            ),
        ),
        lang,
    )


def _failing_checks(room: ControlRoom, run_id: str, story: RunStory) -> dict[str, dict[str, int]]:
    """Failing check reports among each station's current artifacts, as counts per code.
    Read only while the run is held in memory; nothing here changes it."""
    try:
        run = room.run(run_id)
    except NotFound:
        return {}
    out: dict[str, dict[str, int]] = {}
    for st in story.stations:
        if st.kind not in ("tool", "inspector"):
            continue
        for artifact in run.artifacts.current(st.id):
            try:
                counts = failing_check(artifact.payload)
            except Exception:  # a damaged artifact: the review page says so, not the coach
                counts = None
            if counts:
                out[st.id] = counts
    return out


MAX_FLOOR_RUNS = 50  # "at work now" reads the newest active runs only


def floor_for(
    room: ControlRoom, run_id: str, viewer: Principal, cases: Sequence[UseCase], *, lang: str
) -> Floor:
    """One run as a factory floor, from the same story the page shows."""
    detail = may_read_payloads(viewer)
    story = story_for(room, run_id, lang=lang, detail=detail)
    records = [] if story.run.status == "unreadable" else _records(room, run_id)
    line = _line_for(room, run_id, records)
    return build_floor(
        story,
        records,
        use_case=use_case_for(cases, story.run.line),
        lang=lang,
        detail=detail,
        groups=line_groups(line) if line is not None else None,
    )


def floor_now(
    room: ControlRoom, viewer: Principal, cases: Sequence[UseCase], *, lang: str
) -> FloorNow:
    """Everyone at work right now across the active runs: the AI or tool working in each run
    (several when a parallel group runs, ADR 0016), and each gate waiting for a person."""
    active = [
        s
        for s in room.summaries()
        if s.live and s.status in ("running", "awaiting_gate") and not room.is_control(s.id)
    ]
    active.sort(key=lambda s: s.started_at or "", reverse=True)
    at_work = []
    for summary in active[:MAX_FLOOR_RUNS]:
        try:
            at_work.extend(workers(floor_for(room, summary.id, viewer, cases, lang=lang)))
        except (MagisterError, NotFound):
            continue  # a run that ended or became unreadable meanwhile
    return FloorNow(
        active_runs=len(active),
        agents_working=sum(
            1 for w in at_work if w.floor_state == "working" and w.kind in ("agent", "inspector")
        ),
        tools_working=sum(1 for w in at_work if w.floor_state == "working" and w.kind == "tool"),
        gates_waiting=sum(1 for w in at_work if w.floor_state == "deciding"),
        workers=at_work,
    )


def scenarios_view(room: ControlRoom, run_id: str | None, *, lang: str) -> Scenarios:
    """The scenario checklists for one run (default: the newest run), ticked from its chain."""
    if run_id is None:
        runs = [s for s in room.summaries() if not room.is_control(s.id)]
        runs.sort(key=lambda s: s.started_at or "", reverse=True)
        run_id = runs[0].id if runs else None
    records: list[AuditRecord] = []
    status = None
    verified = False
    if run_id is not None:
        if room.is_control(run_id):
            raise NotFound(f"'{run_id}' is the engine's control chain, not a run")
        records = _records(room, run_id)
        status = _summary(room, run_id, records).status
        if status == "unreadable":
            records = []
        elif status == "completed":
            verified = room.verify(run_id).ok
    return Scenarios(
        run_id=run_id,
        items=scenario_progress(
            records,
            status=status,
            verified=verified,
            directory=_directory(room),
            lang=lang,
            run_id=run_id,
        ),
    )


def personas_view(
    room: ControlRoom, tokens: dict[str, str] | None, port: int | None
) -> DemoPersonas:
    people = [
        p
        for p in sorted(_directory(room).values(), key=lambda p: p.id)
        if p.kind is PrincipalKind.HUMAN and p.role is not None
    ]
    return DemoPersonas(
        personas=[
            Persona(
                id=p.id,
                role=p.role.value if p.role else "",
                can=[perm.value for perm in Permission if p.has(perm)],
                token=(tokens or {}).get(p.id),
            )
            for p in people
        ],
        tokens_shown=bool(tokens),
        port=port,
    )


# --------------------------------------------------------------------- router
def visual_router() -> APIRouter:
    api = APIRouter(prefix="/api/v1/visual", tags=["visual"])

    @api.get("/overview")
    def get_overview(ctx: Auth, request: Request) -> Overview:
        """Lines, runs by status, gates waiting (with age), Andon, spend today, verification
        and provenance of the newest runs."""
        return overview(_state(request).room, detail=may_read_payloads(ctx.principal))

    @api.get("/runs/{run_id}/story")
    def get_story(run_id: RunId, ctx: Auth, request: Request, lang: Lang = "en") -> RunStory:
        """The run as a story: stations and their state, gate history, narration."""
        return story_for(
            _state(request).room, run_id, lang=lang, detail=may_read_payloads(ctx.principal)
        )

    @api.get("/runs/{run_id}/audit")
    def get_audit(
        run_id: RunId,
        ctx: Auth,
        request: Request,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=MAX_AUDIT_PAGE)] = 200,
        types: Annotated[str, Query(max_length=200, pattern=r"^[a-z_.,]*$")] = "",
        lang: Lang = "en",
    ) -> AuditView:
        """The audit chain with its verification and head hash; payloads only for people
        with a role."""
        return audit_view(
            _state(request).room,
            run_id,
            principal=ctx.principal,
            types=tuple(t for t in types.split(",") if t),
            offset=offset,
            limit=limit,
            lang=lang,
        )

    @api.get("/costs")
    def get_costs(
        ctx: Auth,
        request: Request,
        run: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,99}$")] = None,
    ) -> CostsView:
        """Spend per run, station and model, from `llm.call` records; budget burn of one run."""
        return costs_view(_state(request).room, run)

    @api.get("/compare")
    def get_compare(
        ctx: Auth,
        request: Request,
        a: Annotated[str, Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,99}$")],
        b: Annotated[str, Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,99}$")],
        lang: Lang = "en",
    ) -> CompareView:
        """Two runs side by side and where their paths diverge."""
        if a == b:
            raise ApiError(400, "invalid_request", "choose two different runs")
        return compare_view(
            _state(request).room, a, b, lang=lang, detail=may_read_payloads(ctx.principal)
        )

    @api.get("/runs/{run_id}/report", response_class=HTMLResponse)
    def get_report(run_id: RunId, ctx: Auth, request: Request, lang: Lang = "en") -> HTMLResponse:
        """The run story as one self-contained HTML file (no external assets), to hand out."""
        room = _state(request).room
        detail = may_read_payloads(ctx.principal)
        story = story_for(room, run_id, lang=lang, detail=detail)
        verify = room.verify(run_id)
        html = render_report(story, verify, lang=lang)
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in run_id)
        return HTMLResponse(
            html,
            headers={
                "Content-Disposition": f'attachment; filename="magister-run-{safe}.html"',
                "Cache-Control": "no-store",
            },
        )

    @api.get("/usecases")
    def get_use_cases(ctx: Auth, request: Request, lang: Lang = "en") -> UseCases:
        """What each installed pack's line is for, in plain language (pack metadata)."""
        cases = getattr(request.app.state, "magister_use_cases", [])
        return use_cases_view(_state(request).room, cases, lang)

    @api.get("/runs/{run_id}/coach")
    def get_coach(run_id: RunId, ctx: Auth, request: Request, lang: Lang = "en") -> Coach:
        """What is happening in the run now, what to do next, and tips, for this viewer."""
        cases = getattr(request.app.state, "magister_use_cases", [])
        return coach_for(_state(request).room, run_id, ctx.principal, cases, lang=lang)

    @api.get("/runs/{run_id}/floor")
    def get_floor(run_id: RunId, ctx: Auth, request: Request, lang: Lang = "en") -> Floor:
        """The run as a factory floor: each station's role, model, inputs, artifacts, cost
        and state, and the hand-offs between them. Read only, from the audit chain."""
        cases = getattr(request.app.state, "magister_use_cases", [])
        return floor_for(_state(request).room, run_id, ctx.principal, cases, lang=lang)

    @api.get("/floor")
    def get_floor_now(ctx: Auth, request: Request, lang: Lang = "en") -> FloorNow:
        """Everyone at work right now, across runs (one station per run: runs work in
        sequence, several runs at the same time)."""
        cases = getattr(request.app.state, "magister_use_cases", [])
        return floor_now(_state(request).room, ctx.principal, cases, lang=lang)

    @api.get("/scenarios")
    def get_scenarios(
        ctx: Auth,
        request: Request,
        run: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,99}$")] = None,
        lang: Lang = "en",
    ) -> Scenarios:
        """The guided scenarios and their checklists, ticked from the run's audit chain."""
        view = scenarios_view(_state(request).room, run, lang=lang)
        if (
            demo_mode(request) is not None
            and _state(request).sessions.people_signed_in(active_within=90) <= 1
        ):
            view.suggested = "alone"
        return view

    @api.get("/demo")
    def get_demo(request: Request) -> DemoStatus:
        """Whether the server runs in demo mode, for the banner (no sign-in needed)."""
        return DemoStatus(demo=demo_mode(request) is not None)

    @api.get("/demo/personas", response_model=DemoPersonas)
    def get_personas(ctx: Auth, request: Request) -> JSONResponse:
        """Demo mode only, loopback only, people only: the demo people, their roles and, with
        --demo-tokens, their tokens (to paste in a private window). Never cached."""
        mode = demo_mode(request)
        if mode is None:
            raise ApiError(404, "not_found", "the server is not in demo mode")
        if not loopback_client(request):
            raise ApiError(403, "forbidden", "demo people are shown only on this machine")
        if not may_read_payloads(ctx.principal):
            raise ApiError(403, "forbidden", "only people see the demo people")
        view = personas_view(_state(request).room, dict(mode.tokens), mode.port)
        return JSONResponse(
            view.model_dump(), headers={"Cache-Control": "no-store", "Pragma": "no-cache"}
        )

    return api


def mount_visual(app: FastAPI) -> None:
    """Add the visual API and its page to the Control Room app."""
    cases, problems = discover_use_cases()
    for problem in problems:
        log.warning("%s", problem)
    app.state.magister_use_cases = cases
    app.include_router(visual_router())
    from .demo_people import demo_people_router  # demo mode only; refused otherwise

    app.include_router(demo_people_router())

    @app.get("/visual", include_in_schema=False)
    def visual_page() -> FileResponse:
        return FileResponse(
            STATIC / "visual.html", media_type="text/html; charset=utf-8", headers=NO_CACHE
        )


__all__ = ["may_read_payloads", "mount_visual", "visual_router"]
