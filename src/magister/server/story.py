"""A run told as a story: station states, gate history and plain-language narration, derived
only from the audit chain (and the line definition, when it is known).

Pure functions, no web framework: the visual API (`visual.py`) and the static report
(`report.py`) both use them. The core stays domain-agnostic: the narration names stations,
gates, models and people, never what a station means.

Free text in records (rejection notes, error messages, Andon reasons) is shown only when
`detail` is True; the API decides that per reader (see `visual.may_read_payloads`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..audit import AuditRecord
from ..line import LineDef
from .models import RunSummary
from .visual_models import (
    BurnPoint,
    GateHistory,
    GateRound,
    Narration,
    RunStory,
    StationState,
)

LANGS = ("en", "it")
TERMINAL_STATUSES = frozenset({"completed", "rejected", "failed", "ended", "interrupted"})

# --------------------------------------------------------------------- templates
# One template per narration code and language. Placeholders are filled with plain text; the
# page inserts the result as text, the report escapes it.
TEMPLATES: dict[str, dict[str, str]] = {
    "en": {
        "run_started": "{actor} started the run on line {line} ({budget}).",
        "run_started_budget": "budget {amount}",
        "run_started_nobudget": "no budget",
        "station_started": "{kind} `{station}` started{attempt}{effect}.",
        "attempt": ", attempt {n}",
        "effect_write": " (it writes)",
        "effect_external": " (it acts outside the system)",
        "station_finished": "`{station}` finished: {n} artifact(s).",
        "station_failed": "`{station}` failed ({error_type}){error}.",
        "llm_call": "Agent `{station}` called model {model}: {tokens} tokens, {cost}.",
        "llm_call_failed": "A model call by `{station}` failed ({error_type}){error}; "
        "charged {cost}.",
        "artifact_proposed": "Artifact {artifact} proposed for review{ai}.",
        "artifact_released": "Artifact {artifact} released without review{ai}.",
        "ai_generated": " (AI-generated)",
        "artifact_edited": "{actor} edited {replaces}; the edit {artifact} needs a second "
        "validator.",
        "gate_requested": "Gate `{gate}` is waiting for a validator ({n} artifact(s) to review).",
        "gate_approve": "{actor} approved at gate `{gate}`{note}.",
        "gate_reject": "{actor} rejected at gate `{gate}`{note}; retry {k}/{max}.",
        "simulated_actor": "{actor} (simulated person)",
        "gate_reject_end": "{actor} rejected at gate `{gate}`{note}; no retries left, "
        "the run ends.",
        "gate_edit": "{actor} edited the work at gate `{gate}`{note}; it returns to the gate.",
        "with_note": " with notes: “{note}”",
        "gate_decision_denied": "Refused: {actor} may not decide at `{gate}`{reason}.",
        "gate_violation": "Gate check failed at `{station}`{detail}: the run stops.",
        "andon_auto": "Andon pulled automatically: {why}.",
        "why_budget": "budget (spent {spent} of {budget})",
        "why_provider": "the provider's spend cap",
        "andon_manual": "{actor} pulled the Andon{scope}{reason}.",
        "scope_global": " for every run",
        "andon_released": "{actor} released the Andon{extra}{reason}.",
        "extra_budget": ", adding {amount} of budget",
        "andon_denied": "Refused: {actor} may not {action} the Andon.",
        "action_pull_andon": "pull",
        "action_release_andon": "release",
        "run_halted": "The line stopped{reason}.",
        "run_completed": "Run completed. Total cost {cost}.",
        "run_ended": "Run ended: {status}{reason}. Total cost {cost}.",
        "line_tampered": "The line definition changed during the run: the run stops.",
        "run_start_denied": "Refused: {actor} may not start {line}{reason}.",
        "run_restored": "The run was restored after a server restart.",
        "demo_started": "The server started in DEMO mode (not for real use){tokens}.",
        "demo_tokens": "; the demo page shows the demo people's tokens",
        "station_interrupted": "`{station}` was interrupted by a server restart.",
        "coalesced": "{n} more identical refusal(s) by {actor} were counted together.",
        "repeats": " ({n} more identical refusal(s) counted)",
        "connector_intent": "`{station}` is about to save {name} through connector `{connector}`.",
        "connector_created": "`{station}` saved the approved file through connector `{connector}`.",
        "connector_present": "`{station}` found the same approved file already saved through "
        "`{connector}`.",
        "connector_not_written": "`{station}` could not save the approved file ({code}); nothing "
        "was written.",
        "connector_unknown": "`{station}` cannot tell whether the approved file was saved "
        "({code}).",
        "connector_unresolved": "The run ended before the save of {name} was confirmed: a person "
        "must look for the file.",
        "why_write_failed": "the approved file could not be saved ({code})",
        "why_write_unknown": "it is not certain that the approved file was saved ({code})",
        "generic": "{type} by {actor}.",
        "reason": ": “{reason}”",
        "kind_agent": "Agent",
        "kind_tool": "Tool",
        "kind_inspector": "Inspector",
        "kind_gate": "Gate",
        "kind_station": "Station",
        "st_completed": "completed",
        "st_rejected": "rejected",
        "st_failed": "failed",
        "st_stopped": "stopped",
    },
    "it": {
        "run_started": "{actor} ha avviato l'esecuzione sulla linea {line} ({budget}).",
        "run_started_budget": "budget {amount}",
        "run_started_nobudget": "senza budget",
        "station_started": "{kind} `{station}` è partito{attempt}{effect}.",
        "attempt": ", tentativo {n}",
        "effect_write": " (scrive)",
        "effect_external": " (agisce fuori dal sistema)",
        "station_finished": "`{station}` ha finito: {n} artefatto/i.",
        "station_failed": "`{station}` è fallito ({error_type}){error}.",
        "llm_call": "L'agente `{station}` ha chiamato il modello {model}: {tokens} token, {cost}.",
        "llm_call_failed": "Una chiamata al modello di `{station}` è fallita "
        "({error_type}){error}; addebitati {cost}.",
        "artifact_proposed": "Artefatto {artifact} proposto per la revisione{ai}.",
        "artifact_released": "Artefatto {artifact} rilasciato senza revisione{ai}.",
        "ai_generated": " (generato da IA)",
        "artifact_edited": "{actor} ha modificato {replaces}; la modifica {artifact} richiede "
        "un secondo validatore.",
        "gate_requested": "Il gate `{gate}` attende un validatore ({n} artefatto/i da rivedere).",
        "gate_approve": "{actor} ha approvato al gate `{gate}`{note}.",
        "gate_reject": "{actor} ha respinto al gate `{gate}`{note}; nuovo tentativo {k}/{max}.",
        "simulated_actor": "{actor} (persona simulata)",
        "gate_reject_end": "{actor} ha respinto al gate `{gate}`{note}; tentativi esauriti, "
        "l'esecuzione termina.",
        "gate_edit": "{actor} ha modificato il lavoro al gate `{gate}`{note}; torna al gate.",
        "with_note": " con la nota: «{note}»",
        "gate_decision_denied": "Rifiutato: {actor} non può decidere al gate `{gate}`{reason}.",
        "gate_violation": "Controllo del gate fallito a `{station}`{detail}: "
        "l'esecuzione si ferma.",
        "andon_auto": "Andon tirato automaticamente: {why}.",
        "why_budget": "budget (spesi {spent} su {budget})",
        "why_provider": "il tetto di spesa del provider",
        "andon_manual": "{actor} ha tirato l'Andon{scope}{reason}.",
        "scope_global": " per tutte le esecuzioni",
        "andon_released": "{actor} ha rilasciato l'Andon{extra}{reason}.",
        "extra_budget": ", aggiungendo {amount} di budget",
        "andon_denied": "Rifiutato: {actor} non può {action} l'Andon.",
        "action_pull_andon": "tirare",
        "action_release_andon": "rilasciare",
        "run_halted": "La linea si è fermata{reason}.",
        "run_completed": "Esecuzione completata. Costo totale {cost}.",
        "run_ended": "Esecuzione terminata: {status}{reason}. Costo totale {cost}.",
        "line_tampered": "La definizione della linea è cambiata durante l'esecuzione: "
        "l'esecuzione si ferma.",
        "run_start_denied": "Rifiutato: {actor} non può avviare {line}{reason}.",
        "run_restored": "L'esecuzione è stata ripristinata dopo un riavvio del server.",
        "demo_started": "Il server è partito in modalità DEMO (non per uso reale){tokens}.",
        "demo_tokens": "; la pagina della demo mostra i token delle persone della demo",
        "station_interrupted": "`{station}` è stata interrotta da un riavvio del server.",
        "coalesced": "Altri {n} rifiuti identici di {actor} sono stati contati insieme.",
        "repeats": " (altri {n} rifiuti identici contati)",
        "connector_intent": "`{station}` sta per salvare {name} con il connettore `{connector}`.",
        "connector_created": "`{station}` ha salvato il file approvato con il connettore "
        "`{connector}`.",
        "connector_present": "`{station}` ha trovato lo stesso file approvato già salvato con "
        "`{connector}`.",
        "connector_not_written": "`{station}` non è riuscita a salvare il file approvato "
        "({code}); non è stato scritto nulla.",
        "connector_unknown": "`{station}` non può dire se il file approvato è stato salvato "
        "({code}).",
        "connector_unresolved": "L'esecuzione è finita prima di confermare il salvataggio di "
        "{name}: una persona deve cercare il file.",
        "why_write_failed": "il file approvato non è stato salvato ({code})",
        "why_write_unknown": "non è certo che il file approvato sia stato salvato ({code})",
        "generic": "{type} da {actor}.",
        "reason": ": «{reason}»",
        "kind_agent": "Agente",
        "kind_tool": "Strumento",
        "kind_inspector": "Ispettore",
        "kind_gate": "Gate",
        "kind_station": "Stazione",
        "st_completed": "completata",
        "st_rejected": "respinta",
        "st_failed": "fallita",
        "st_stopped": "fermata",
    },
}

MAX_FREE_TEXT = 280  # characters of a note, error or reason shown in one narration line


def _lang(lang: str) -> str:
    return lang if lang in TEMPLATES else "en"


def _s(value: Any, default: str = "?") -> str:
    return value if isinstance(value, str) and value else default


def _n(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def money(value: Any, lang: str = "en") -> str:
    """$0.003, $1.25: up to four decimals, trailing zeros dropped (at least two)."""
    amount = _n(value)
    text = f"{amount:.4f}".rstrip("0")
    whole, _, frac = text.partition(".")
    text = f"{whole}.{frac.ljust(2, '0')}"
    if _lang(lang) == "it":
        text = text.replace(".", ",")
    return f"${text}"


def tokens(value: Any, lang: str = "en") -> str:
    """1234 -> 1.2k (1,2k in Italian)."""
    count = int(_n(value))
    if count < 1000:
        return str(count)
    text = f"{count / 1000:.1f}".removesuffix(".0") + "k"
    return text.replace(".", ",") if _lang(lang) == "it" else text


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_FREE_TEXT else text[: MAX_FREE_TEXT - 1] + "…"


@dataclass(frozen=True)
class _Ctx:
    """What narrating one record needs beyond the record: the gate retry rules and the number
    of rejections at each gate so far (counted in chain order by `narrate_all`)."""

    max_retries: Mapping[str, int | None]
    on_reject: Mapping[str, str | None]
    rejections: Mapping[str, int]


def narrate(
    record: AuditRecord,
    *,
    lang: str = "en",
    detail: bool = True,
    ctx: _Ctx | None = None,
) -> Narration:
    """Tell one audit record in plain language. Unknown types get a generic sentence, so a
    newer engine's records never break the story."""
    lang = _lang(lang)
    tpl = TEMPLATES[lang]
    data = record.data if isinstance(record.data, dict) else {}
    actor = _s(record.actor)
    ctx = ctx or _Ctx({}, {}, {})

    def free(key: str, template: str = "reason") -> str:
        """A free-text field (note, error, reason), only for readers allowed to see payloads."""
        value = data.get(key)
        if not detail or not isinstance(value, str) or not value.strip():
            return ""
        return tpl[template].format(**{"reason" if template == "reason" else "note": _clip(value)})

    def repeats() -> str:
        n = int(_n(data.get("repeats_not_recorded")))
        return tpl["repeats"].format(n=n) if n > 0 else ""

    station = data.get("station") if isinstance(data.get("station"), str) else None
    kind = record.type
    tone = "info"
    if (
        "coalesced" in data
        and kind
        in (
            "gate.decision_denied",
            "andon.denied",
            "run.start_denied",
        )
        and "reason" not in data
        and "gate" not in data
    ):
        n = int(_n(data.get("repeats_not_recorded")))
        text, tone = tpl["coalesced"].format(n=n, actor=actor), "warn"
    elif kind == "run.started":
        budget = data.get("budget_usd")
        budget_text = (
            tpl["run_started_budget"].format(amount=money(budget, lang))
            if _n(budget) > 0
            else tpl["run_started_nobudget"]
        )
        text = tpl["run_started"].format(actor=actor, line=_s(data.get("line")), budget=budget_text)
        tone = "human"
    elif kind == "station.started":
        k = _s(data.get("kind"), "station")
        attempt = int(_n(data.get("attempt"))) or 1
        effect = _s(data.get("side_effect"), "read")
        text = tpl["station_started"].format(
            kind=tpl.get(f"kind_{k}", tpl["kind_station"]),
            station=_s(station),
            attempt=tpl["attempt"].format(n=attempt) if attempt > 1 else "",
            effect=tpl.get(f"effect_{effect}", ""),
        )
        tone = "ai" if k in ("agent", "inspector") else "system"
    elif kind == "station.finished":
        produced = data.get("artifacts")
        n = len(produced) if isinstance(produced, list) else 0
        text, tone = tpl["station_finished"].format(station=_s(station), n=n), "ok"
    elif kind == "station.failed":
        error = free("error", "reason")
        text = tpl["station_failed"].format(
            station=_s(station), error_type=_s(data.get("error_type"), "error"), error=error
        )
        tone = "bad"
    elif kind == "llm.call":
        provider, model = _s(data.get("provider")), _s(data.get("model"))
        shown = model if provider in ("?", model) else f"{model} ({provider})"
        total = _n(data.get("tokens_in")) + _n(data.get("tokens_out"))
        text = tpl["llm_call"].format(
            station=_s(station),
            model=shown,
            tokens=tokens(total, lang),
            cost=money(data.get("cost_usd"), lang),
        )
        tone = "ai"
    elif kind == "llm.call_failed":
        text = tpl["llm_call_failed"].format(
            station=_s(station),
            error_type=_s(data.get("error_type"), "error"),
            error=free("error"),
            cost=money(data.get("charged_usd"), lang),
        )
        tone = "bad"
    elif kind in ("artifact.proposed", "artifact.released"):
        key = "artifact_proposed" if kind == "artifact.proposed" else "artifact_released"
        ai = tpl["ai_generated"] if data.get("ai_generated") is True else ""
        text = tpl[key].format(artifact=_s(data.get("artifact")), ai=ai)
        tone = "ai" if ai else "info"
    elif kind == "artifact.edited":
        text = tpl["artifact_edited"].format(
            actor=actor, replaces=_s(data.get("replaces")), artifact=_s(data.get("artifact"))
        )
        tone = "human"
    elif kind == "gate.requested":
        artifacts = data.get("artifacts")
        n = len(artifacts) if isinstance(artifacts, list) else 0
        text, tone = tpl["gate_requested"].format(gate=_s(data.get("gate")), n=n), "warn"
        station = _s(data.get("gate"))
    elif kind == "gate.decided":
        gate = _s(data.get("gate"))
        station = gate
        if data.get("simulated_person") is True:  # a demo server decided for a demo person
            actor = tpl["simulated_actor"].format(actor=actor)
        decision = _s(data.get("decision"))
        note = free("note", "with_note")
        if decision == "reject":
            n_rejected = ctx.rejections.get(gate, 1)
            limit = ctx.max_retries.get(gate)
            ends = ctx.on_reject.get(gate) == "end" or (limit is not None and n_rejected > limit)
            if ends:
                text = tpl["gate_reject_end"].format(actor=actor, gate=gate, note=note)
            else:
                text = tpl["gate_reject"].format(
                    actor=actor,
                    gate=gate,
                    note=note,
                    k=n_rejected,
                    max="?" if limit is None else limit,
                )
            tone = "bad"
        elif decision == "edit":
            text, tone = tpl["gate_edit"].format(actor=actor, gate=gate, note=note), "human"
        else:
            text, tone = tpl["gate_approve"].format(actor=actor, gate=gate, note=note), "ok"
    elif kind == "gate.decision_denied":
        gate = _s(data.get("gate"))
        station = gate
        text = tpl["gate_decision_denied"].format(actor=actor, gate=gate, reason=free("reason"))
        text += repeats()
        tone = "warn"
    elif kind == "gate.violation":
        text = tpl["gate_violation"].format(station=_s(station), detail=free("detail"))
        tone = "bad"
    elif kind == "andon.pulled":
        reason = _s(data.get("reason"), "")
        if data.get("automatic") is True:
            if reason == "budget_exceeded":
                why = tpl["why_budget"].format(
                    spent=money(data.get("spent_usd"), lang),
                    budget=money(data.get("budget_usd"), lang),
                )
            elif reason == "provider_budget_exceeded":
                why = tpl["why_provider"]
            elif reason in ("connector_write_failed", "connector_write_unknown"):  # ADR 0031
                why = tpl["why_" + reason.removeprefix("connector_")].format(
                    code=_s(data.get("code"))
                )
            else:
                why = _clip(reason) if detail and reason else "?"
            text = tpl["andon_auto"].format(why=why)
        else:
            scope = tpl["scope_global"] if data.get("scope") == "global" else ""
            text = tpl["andon_manual"].format(actor=actor, scope=scope, reason=free("reason"))
        tone = "bad"
    elif kind == "andon.released":
        extra = data.get("extra_budget_usd")
        extra_text = tpl["extra_budget"].format(amount=money(extra, lang)) if _n(extra) > 0 else ""
        text = tpl["andon_released"].format(actor=actor, extra=extra_text, reason=free("reason"))
        tone = "ok"
    elif kind == "andon.denied":
        action = tpl.get(f"action_{_s(data.get('action'), '')}", _s(data.get("action")))
        text = tpl["andon_denied"].format(actor=actor, action=action) + repeats()
        tone = "warn"
    elif kind == "run.halted":
        text, tone = tpl["run_halted"].format(reason=free("reason")), "bad"
    elif kind == "run.completed":
        text, tone = tpl["run_completed"].format(cost=money(data.get("cost_usd"), lang)), "ok"
    elif kind == "run.ended":
        status = _s(data.get("status"), "ended")
        text = tpl["run_ended"].format(
            status=tpl.get(f"st_{status}", status),
            reason=free("reason"),
            cost=money(data.get("cost_usd"), lang),
        )
        tone = "bad"
    elif kind == "line.tampered":
        text, tone = tpl["line_tampered"], "bad"
    elif kind == "run.start_denied":
        text = tpl["run_start_denied"].format(
            actor=actor, line=_s(data.get("line")), reason=free("reason")
        )
        text += repeats()
        tone = "warn"
    elif kind == "run.restored":
        text, tone = tpl["run_restored"], "system"
    elif kind == "demo.started":
        shown = tpl["demo_tokens"] if data.get("tokens_shown") is True else ""
        text, tone = tpl["demo_started"].format(tokens=shown), "warn"
    elif kind == "station.interrupted":
        text, tone = tpl["station_interrupted"].format(station=_s(station)), "warn"
    elif kind in ("connector.intent", "connector.called", "connector.unresolved"):  # ADR 0031
        outcome = _s(data.get("outcome"))
        which = (
            {"created": "created", "already_present": "present", "not_written": "not_written"}.get(
                outcome, "unknown"
            )
            if kind == "connector.called"
            else kind.removeprefix("connector.")
        )
        text = tpl[f"connector_{which}"].format(
            station=_s(station),
            connector=_s(data.get("connector")),
            name=_s(data.get("name")),
            code=_s(data.get("code")),
        )
        tone = {"intent": "system", "created": "ok", "present": "ok"}.get(which, "bad")
    else:
        text, tone = tpl["generic"].format(type=kind, actor=actor), "system"
    return Narration(
        seq=record.seq,
        ts=record.ts,
        type=record.type,
        actor=actor,
        station=station,
        tone=tone,
        text=text,
    )


def _gate_rules(line: LineDef | None) -> tuple[dict[str, int | None], dict[str, str | None]]:
    if line is None:
        return {}, {}
    gates = [s for s in line.stations if s.kind.value == "gate"]
    return {g.id: g.max_retries for g in gates}, {g.id: g.on_reject for g in gates}


def narrate_all(
    records: Sequence[AuditRecord],
    *,
    line: LineDef | None = None,
    lang: str = "en",
    detail: bool = True,
) -> list[Narration]:
    """Every record, in chain order, with retry counts per gate."""
    max_retries, on_reject = _gate_rules(line)
    rejections: dict[str, int] = {}
    out: list[Narration] = []
    for r in records:
        data = r.data if isinstance(r.data, dict) else {}
        if r.type == "gate.decided" and data.get("decision") == "reject":
            gate = _s(data.get("gate"))
            rejections[gate] = rejections.get(gate, 0) + 1
        ctx = _Ctx(max_retries, on_reject, dict(rejections))
        out.append(narrate(r, lang=lang, detail=detail, ctx=ctx))
    return out


# ------------------------------------------------------------------------- story
def _stations_from_line(line: LineDef) -> list[StationState]:
    return [
        StationState(
            id=s.id,
            kind=s.kind.value,
            side_effect=s.side_effect.value,
            inputs=list(s.inputs),
            reviews=list(s.reviews),
            on_reject=s.on_reject if s.kind.value == "gate" else None,
            max_retries=s.max_retries if s.kind.value == "gate" else None,
            state="pending",
            attempts=0,
            calls=0,
            tokens=0,
            cost_usd=0.0,
            current=False,
        )
        for s in line.stations
    ]


def _stations_from_records(records: Sequence[AuditRecord]) -> list[StationState]:
    """Without the line definition: the stations the chain mentions, in first-seen order."""
    seen: dict[str, StationState] = {}
    for r in records:
        data = r.data if isinstance(r.data, dict) else {}
        if r.type == "station.started":
            sid, kind, effect = (
                _s(data.get("station")),
                _s(data.get("kind"), "agent"),
                _s(data.get("side_effect"), "read"),
            )
        elif r.type == "gate.requested":
            sid, kind, effect = _s(data.get("gate")), "gate", "read"
        else:
            continue
        if sid not in seen:
            seen[sid] = StationState(
                id=sid,
                kind=kind,
                side_effect=effect,
                inputs=[],
                reviews=[],
                on_reject=None,
                max_retries=None,
                state="pending",
                attempts=0,
                calls=0,
                tokens=0,
                cost_usd=0.0,
                current=False,
            )
    return list(seen.values())


def build_story(
    summary: RunSummary,
    records: Sequence[AuditRecord],
    *,
    line: LineDef | None,
    lang: str = "en",
    detail: bool = True,
) -> RunStory:
    """The story of one run. `line` is the run's line definition when known (live runs, or a
    history run whose installed line has the recorded fingerprint); otherwise the stations
    are rebuilt from the records and `stations_from` says so."""
    stations = _stations_from_line(line) if line is not None else _stations_from_records(records)
    by_id = {s.id: s for s in stations}
    gates: dict[str, GateHistory] = {
        s.id: GateHistory(gate=s.id, max_retries=s.max_retries, on_reject=s.on_reject, rounds=[])
        for s in stations
        if s.kind == "gate"
    }
    last_touched: str | None = None
    waiting_since: str | None = None
    burn: list[BurnPoint] = []
    spent = 0.0

    def station(sid: Any) -> StationState | None:
        return by_id.get(sid) if isinstance(sid, str) else None

    for r in records:
        data = r.data if isinstance(r.data, dict) else {}
        # A worker of an orchestration (ADR 0025) names its master as `station` and carries
        # `worker`: its start, end or failure is not the master's (the floor draws it in its
        # wave); its model calls count in the master's cost.
        worker = isinstance(data.get("worker"), dict)
        if worker and r.type in ("station.started", "station.finished", "station.failed"):
            pass
        elif r.type == "station.started":
            st = station(data.get("station"))
            if st is not None:
                st.state, st.attempts = "running", st.attempts + 1
                last_touched = st.id
        elif r.type == "station.finished":
            st = station(data.get("station"))
            if st is not None:
                st.state, last_touched = "done", st.id
        elif r.type in ("station.failed", "gate.violation"):
            st = station(data.get("station"))
            if st is not None:
                st.state, last_touched = "failed", st.id
        elif r.type == "station.interrupted":
            st = station(data.get("station"))
            if st is not None:
                st.state = "stopped"
        elif r.type in ("llm.call", "llm.call_failed"):
            st = station(data.get("station"))
            cost = _n(data.get("cost_usd") if r.type == "llm.call" else data.get("charged_usd"))
            if st is not None:
                st.cost_usd = round(st.cost_usd + cost, 8)
                if r.type == "llm.call":
                    st.calls += 1
                    st.tokens += int(_n(data.get("tokens_in")) + _n(data.get("tokens_out")))
            spent = round(spent + cost, 8)
            burn.append(BurnPoint(seq=r.seq, ts=r.ts, cost_usd=spent))
        elif r.type == "gate.requested":
            gid = _s(data.get("gate"))
            st = station(gid)
            if st is not None:
                st.state, st.attempts, last_touched = "waiting", st.attempts + 1, st.id
            history = gates.setdefault(
                gid, GateHistory(gate=gid, max_retries=None, on_reject=None, rounds=[])
            )
            artifacts = data.get("artifacts")
            history.rounds.append(
                GateRound(
                    request=_s(data.get("request")),
                    requested_seq=r.seq,
                    requested_at=r.ts,
                    artifacts=[a for a in artifacts if isinstance(a, str)]
                    if isinstance(artifacts, list)
                    else [],
                    decision=None,
                    by=None,
                    note=None,
                    decided_at=None,
                    refusals=[],
                )
            )
            waiting_since = r.ts
        elif r.type == "gate.decided":
            gid = _s(data.get("gate"))
            decision = _s(data.get("decision"))
            st = station(gid)
            if st is not None:
                st.state = {"approve": "approved", "reject": "rejected"}.get(decision, "waiting")
                last_touched = st.id
            decided = gates.get(gid)
            if decided is not None and decided.rounds:
                rnd = decided.rounds[-1]
                note = data.get("note")
                rnd.decision, rnd.by, rnd.decided_at = decision, r.actor, r.ts
                rnd.simulated = data.get("simulated_person") is True
                rnd.note = _clip(note) if detail and isinstance(note, str) and note else None
            waiting_since = None
        elif r.type == "gate.decision_denied":
            denied_at = gates.get(_s(data.get("gate")))
            if (
                denied_at is not None
                and denied_at.rounds
                and r.actor not in denied_at.rounds[-1].refusals
            ):
                denied_at.rounds[-1].refusals.append(r.actor)
        elif r.type == "run.halted":
            for st in stations:
                if st.state == "running":
                    st.state = "stopped"
    # A rejected gate that sent the run back shows "rejected" only until it reopens; once the
    # run went on past it, stations re-run after it tell the rest.
    status = summary.status
    current: str | None = None
    active = [s for s in stations if s.state in ("running", "waiting")]
    halted = [s for s in stations if s.state == "stopped"]  # stopped in the middle of a station
    if active:
        current = active[-1].id
    elif halted:
        current = halted[-1].id
    elif status == "stopped" or (status in TERMINAL_STATUSES and status != "completed"):
        current = last_touched
        if status == "stopped":
            nxt = _next_pending(stations, last_touched)
            if nxt is not None:
                nxt.state, current = "stopped", nxt.id
    if status in TERMINAL_STATUSES:
        for st in stations:
            if st.state in ("running", "waiting"):
                st.state = "stopped"
        waiting_since = None if status != "awaiting_gate" else waiting_since
    for st in stations:
        st.current = st.id == current
    head = records[-1].hash if records else ""
    version = f"{len(records)}:{head[:16]}:{status}:{lang}:{int(detail)}"
    return RunStory(
        run=summary,
        version=version,
        stations=stations,
        stations_from="line" if line is not None else "audit",
        gates=[g for g in gates.values() if g.rounds or g.gate in by_id],
        narration=narrate_all(records, line=line, lang=lang, detail=detail),
        current=current,
        waiting_since=waiting_since if status == "awaiting_gate" else None,
        burn=burn,
        payloads_visible=detail,
        lang=_lang(lang),
    )


def _next_pending(stations: list[StationState], after: str | None) -> StationState | None:
    start = 0
    if after is not None:
        for i, st in enumerate(stations):
            if st.id == after:
                start = i + 1
    for st in stations[start:]:
        if st.state == "pending":
            return st
    return None


# ----------------------------------------------------------------------- compare
def steps(story: RunStory) -> list[str]:
    """The run as a sequence of comparable steps: stations finished or failed, gate decisions.
    Model output and timings are left out on purpose: two runs of the same line differ there
    every time; this is about the path they took."""
    out: list[str] = []
    for n in story.narration:
        if n.type in ("station.finished", "station.failed", "gate.violation") and n.station:
            out.append(f"{n.station}:{'ok' if n.type == 'station.finished' else 'failed'}")
        elif n.type == "gate.decided" and n.station:
            decision = "approve" if n.tone == "ok" else "reject" if n.tone == "bad" else "edit"
            out.append(f"{n.station}:{decision}")
        elif n.type in ("andon.pulled", "run.halted"):
            out.append("andon")
    return out


def stopped_kind(story: RunStory) -> str | None:
    """Who or what stopped a run that did not complete: `gate` (a person rejected), `check`
    (a tool station, a deterministic check, failed), `agent` (an AI station failed), `andon`,
    `integrity` (a gate check or the line definition) or `other`. None if it did not stop."""
    status = story.run.status
    if status in ("completed", "running", "awaiting_gate"):
        return None
    kinds = {s.id: s.kind for s in story.stations}
    for n in reversed(story.narration):
        if n.type == "gate.decided" and n.tone == "bad":
            return "gate"
        if n.type == "station.failed":
            return "check" if kinds.get(n.station or "") == "tool" else "agent"
        if n.type in ("gate.violation", "line.tampered"):
            return "integrity"
        if n.type == "andon.pulled":
            return "andon"
    return "other"


def stopped_by(story: RunStory, lang: str = "en") -> str | None:
    """What stopped a run that did not complete: the gate, the failed check or the Andon.
    None for a completed run, or one still in progress."""
    status = story.run.status
    if status in ("completed", "running", "awaiting_gate"):
        return None
    for n in reversed(story.narration):
        if n.type == "gate.decided" and n.tone == "bad":
            return n.text
        if n.type in ("station.failed", "gate.violation", "line.tampered", "andon.pulled"):
            return n.text
    return story.run.end_reason
