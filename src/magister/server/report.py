"""The run story as one self-contained HTML file: a hand-out after a demo.

No script, no external asset (styles inline in one <style> element, no fonts, no images), so
the file opens anywhere, prints well, and cannot run anything. Every value is escaped.
"""

from __future__ import annotations

from datetime import datetime, timezone
from html import escape

from .models import VerifyOut
from .story import money, tokens
from .visual_models import RunStory, StationState

_TEXT: dict[str, dict[str, str]] = {
    "en": {
        "title": "Run report",
        "generated": "Generated {when} from the run's audit chain by the Magister Control Room.",
        "line": "Line",
        "status": "Status",
        "started_by": "Started by",
        "started_at": "Started at",
        "cost": "Cost",
        "budget": "budget",
        "no_budget": "no budget",
        "provenance": "Provenance",
        "model_sim": "simulated model",
        "demo_run": "DEMO run (magister serve --demo): a demonstration, not evidence of who "
        "approved",
        "model_live": "real model",
        "people_real": "real people decided at the gates",
        "people_sim": "simulated people",
        "people_sim_n": "{n} decisions by simulated people (demo mode)",
        "people_sim_n_one": "1 decision by a simulated person (demo mode)",
        "flag_only": "written before ADR 0008: people may have been real",
        "verify": "Audit verification",
        "verify_ok": "The chain verifies with the server's key",
        "verify_fail": "The chain does NOT verify",
        "records": "records",
        "head": "head hash",
        "the_line": "The line",
        "from_audit": "Stations rebuilt from the audit records (the installed line differs).",
        "gates": "Gate history",
        "gate": "Gate",
        "round": "Round",
        "decision": "Decision",
        "by": "By",
        "note": "Note",
        "waiting": "waiting",
        "approve": "approved",
        "reject": "rejected",
        "edit": "edited",
        "story": "What happened",
        "costs": "Cost per station",
        "station": "Station",
        "calls": "Model calls",
        "tokens": "Tokens",
        "withheld": "Notes and messages are withheld for the role that exported this report.",
        "no_gates": "No gate was reached.",
        "s_pending": "not reached",
        "s_running": "running",
        "s_done": "done",
        "s_waiting": "waiting for a human",
        "s_approved": "approved",
        "s_rejected": "rejected",
        "s_failed": "failed",
        "s_stopped": "stopped",
        "k_agent": "agent",
        "k_tool": "tool",
        "k_inspector": "inspector",
        "k_gate": "gate",
        "e_read": "reads only",
        "e_write": "writes",
        "e_external": "acts outside",
        "on_reject": "on reject: back to {to}, at most {n} retries",
        "on_reject_end": "on reject: the run ends",
    },
    "it": {
        "title": "Report dell'esecuzione",
        "generated": "Generato il {when} dalla catena di audit dell'esecuzione, dalla Control Room "
        "di Magister.",
        "line": "Linea",
        "status": "Stato",
        "started_by": "Avviata da",
        "started_at": "Avviata il",
        "cost": "Costo",
        "budget": "budget",
        "no_budget": "senza budget",
        "provenance": "Provenienza",
        "model_sim": "modello simulato",
        "demo_run": "Esecuzione DEMO (magister serve --demo): una dimostrazione, non una prova "
        "di chi ha approvato",
        "model_live": "modello reale",
        "people_real": "persone reali hanno deciso ai gate",
        "people_sim": "persone simulate",
        "people_sim_n": "{n} decisioni di persone simulate (modalità demo)",
        "people_sim_n_one": "1 decisione di una persona simulata (modalità demo)",
        "flag_only": "scritta prima dell'ADR 0008: le persone potevano essere reali",
        "verify": "Verifica dell'audit",
        "verify_ok": "La catena è verificata con la chiave del server",
        "verify_fail": "La catena NON è verificata",
        "records": "record",
        "head": "hash di testa",
        "the_line": "La linea",
        "from_audit": "Stazioni ricostruite dai record di audit (la linea installata è diversa).",
        "gates": "Storia dei gate",
        "gate": "Gate",
        "round": "Giro",
        "decision": "Decisione",
        "by": "Da",
        "note": "Nota",
        "waiting": "in attesa",
        "approve": "approvato",
        "reject": "respinto",
        "edit": "modificato",
        "story": "Cosa è successo",
        "costs": "Costo per stazione",
        "station": "Stazione",
        "calls": "Chiamate al modello",
        "tokens": "Token",
        "withheld": "Note e messaggi sono nascosti per il ruolo che ha esportato il report.",
        "no_gates": "Nessun gate raggiunto.",
        "s_pending": "non raggiunta",
        "s_running": "in corso",
        "s_done": "fatta",
        "s_waiting": "attende una persona",
        "s_approved": "approvato",
        "s_rejected": "respinto",
        "s_failed": "fallita",
        "s_stopped": "fermata",
        "k_agent": "agente",
        "k_tool": "strumento",
        "k_inspector": "ispettore",
        "k_gate": "gate",
        "e_read": "solo lettura",
        "e_write": "scrive",
        "e_external": "agisce fuori",
        "on_reject": "se respinto: torna a {to}, al massimo {n} tentativi",
        "on_reject_end": "se respinto: l'esecuzione termina",
    },
}

_ICON = {
    "pending": "○",
    "running": "▶",
    "done": "✔",
    "waiting": "⏸",
    "approved": "✔",
    "rejected": "✖",
    "failed": "✖",
    "stopped": "⛔",
}

_CSS = """
:root{--bg:#fff;--fg:#15171c;--mut:#545b67;--bd:#d5d9e0;--ok:#12703f;--okb:#e3f4ea;
--warn:#8a4f00;--warnb:#fdf0dc;--bad:#b0202a;--badb:#fde6e7;--info:#1d5fa8;--infob:#e2eefb;
--ai:#5c33a3;--aib:#efe8fb;color-scheme:light}
@media (prefers-color-scheme:dark){:root{--bg:#181b21;--fg:#e8eaee;--mut:#a3aab6;
--bd:#2e333d;--ok:#6fd39b;--okb:#173325;--warn:#f3b860;--warnb:#3a2a12;--bad:#ff8a8f;
--badb:#3d1a1d;--info:#8cc0ff;--infob:#172a40;--ai:#c4a6ff;--aib:#2b2140;color-scheme:dark}}
*{box-sizing:border-box}
body{margin:0 auto;max-width:960px;padding:24px;background:var(--bg);color:var(--fg);
font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
h1{font-size:1.6rem;margin:0 0 4px}h2{font-size:1.2rem;margin:28px 0 8px}
.mut{color:var(--mut)}.mono{font-family:ui-monospace,Consolas,monospace}
dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 16px;margin:12px 0}
dt{color:var(--mut)}dd{margin:0}
.flow{display:flex;flex-wrap:wrap;gap:8px 18px;align-items:stretch;list-style:none;padding:0}
.flow li{border:1px solid var(--bd);border-radius:10px;padding:8px 10px;min-width:150px}
.flow li.gate{border-width:2px;border-style:double}
.flow li.cur{outline:3px solid var(--info);outline-offset:2px}
.st{display:inline-block;border-radius:999px;padding:0 8px;font-size:.85rem;font-weight:600}
.s-done,.s-approved{background:var(--okb);color:var(--ok)}
.s-waiting,.s-running{background:var(--warnb);color:var(--warn)}
.s-failed,.s-rejected,.s-stopped{background:var(--badb);color:var(--bad)}
.s-pending{background:transparent;color:var(--mut);border:1px solid var(--bd)}
.flow li{position:relative}.flow li+li::before{content:"→";position:absolute;left:-14px;
top:40%;color:var(--mut)}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:6px 8px;
border-bottom:1px solid var(--bd);vertical-align:top}th{color:var(--mut);font-weight:600}
td.num{text-align:right;font-variant-numeric:tabular-nums}
ol.story{padding-left:0;list-style:none}ol.story li{padding:6px 0 6px 12px;
border-left:4px solid var(--bd);margin:4px 0}
.t-ok{border-left-color:var(--ok)!important}.t-bad{border-left-color:var(--bad)!important}
.t-warn{border-left-color:var(--warn)!important}.t-ai{border-left-color:var(--ai)!important}
.t-human{border-left-color:var(--info)!important}
.ok{color:var(--ok)}.bad{color:var(--bad)}
.hash{word-break:break-all}
@media print{body{padding:0}.flow li.cur{outline-color:#000}}
"""


def _when(ts: str | None) -> str:
    if not ts:
        return "-"
    try:
        return datetime.fromisoformat(ts).strftime("%Y-%m-%d %H:%M:%S UTC")
    except ValueError:
        return ts


def _station(st: StationState, t: dict[str, str]) -> str:
    rule = ""
    if st.kind == "gate":
        rule = (
            t["on_reject_end"]
            if st.on_reject in (None, "end")
            else t["on_reject"].format(to=st.on_reject, n=st.max_retries)
        )
        rule = f'<div class="mut">{escape(rule)}</div>'
    effect = (
        "" if st.kind == "gate" else f" · {escape(t.get('e_' + st.side_effect, st.side_effect))}"
    )
    current = ' aria-current="step"' if st.current else ""
    return (
        f'<li class="{"gate" if st.kind == "gate" else ""}{" cur" if st.current else ""}"{current}>'
        f'<strong class="mono">{escape(st.id)}</strong>'
        f'<div class="mut">{escape(t.get("k_" + st.kind, st.kind))}{effect}</div>'
        f'<span class="st s-{escape(st.state)}">{_ICON.get(st.state, "")} '
        f"{escape(t.get('s_' + st.state, st.state))}</span>{rule}</li>"
    )


def render_report(story: RunStory, verify: VerifyOut, *, lang: str = "en") -> str:
    t = _TEXT.get(lang, _TEXT["en"])
    run = story.run
    e = escape
    if not run.provenance_declared:
        provenance = t["flag_only"]
    else:
        model = (
            t["model_sim"]
            if run.model_simulated
            else f"{t['model_live']} ({run.model_provider or '?'} / {run.model_name or '?'})"
        )
        n = run.simulated_decisions
        people = (
            t["people_sim"]
            if run.people_simulated
            else t["people_sim_n_one"]
            if n == 1
            else t["people_sim_n"].format(n=n)
            if n
            else t["people_real"]
        )
        provenance = f"{model}; {people}"
    if run.demo:
        provenance = f"{t['demo_run']}. {provenance}"
    budget = f"{money(run.budget_usd, lang)} {t['budget']}" if run.budget_usd else t["no_budget"]
    verdict = (
        f'<p class="ok">✔ {e(t["verify_ok"])}</p>'
        if verify.ok
        else f'<p class="bad">✖ {e(t["verify_fail"])}: {e(verify.error or "")}</p>'
    )
    flow = "".join(_station(st, t) for st in story.stations)
    rows = []
    for g in story.gates:
        for i, rnd in enumerate(g.rounds, 1):
            decision = t.get(rnd.decision or "waiting", rnd.decision or "")
            rows.append(
                f'<tr><td class="mono">{e(g.gate)}</td><td class="num">{i}</td>'
                f"<td>{e(decision)}</td><td>{e(rnd.by or '-')}</td>"
                f"<td>{e(rnd.note or '')}</td>"
                f"<td>{e(_when(rnd.decided_at or rnd.requested_at))}</td>"
                "</tr>"
            )
    gates = (
        f'<table><thead><tr><th scope="col">{e(t["gate"])}</th><th scope="col">{e(t["round"])}'
        f'</th><th scope="col">{e(t["decision"])}</th><th scope="col">{e(t["by"])}</th>'
        f'<th scope="col">{e(t["note"])}</th><th scope="col">UTC</th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
        if rows
        else f'<p class="mut">{e(t["no_gates"])}</p>'
    )
    story_items = "".join(
        f'<li class="t-{e(n.tone)}"><span class="mut mono">#{n.seq} {e(_when(n.ts))}</span><br>'
        f"{e(n.text)}</li>"
        for n in story.narration
    )
    cost_rows = "".join(
        f'<tr><td class="mono">{e(st.id)}</td><td class="num">{st.calls}</td>'
        f'<td class="num">{e(tokens(st.tokens, lang))}</td>'
        f'<td class="num">{e(money(st.cost_usd, lang))}</td></tr>'
        for st in story.stations
        if st.calls or st.cost_usd
    )
    costs = (
        f'<table><thead><tr><th scope="col">{e(t["station"])}</th><th scope="col">{e(t["calls"])}'
        f'</th><th scope="col">{e(t["tokens"])}</th><th scope="col">{e(t["cost"])}</th></tr>'
        f"</thead><tbody>{cost_rows}</tbody></table>"
        if cost_rows
        else ""
    )
    outcome = " - " + e(run.end_reason) if run.end_reason and story.payloads_visible else ""
    withheld = "" if story.payloads_visible else f'<p class="mut">{e(t["withheld"])}</p>'
    generated = t["generated"].format(
        when=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    )
    from_audit = (
        f'<p class="mut">{e(t["from_audit"])}</p>' if story.stations_from == "audit" else ""
    )
    return f"""<!doctype html>
<html lang="{e(story.lang)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{e(t["title"])} · {e(run.id)}</title>
<style>{_CSS}</style>
</head>
<body>
<header>
<p class="mut">Magister · {e(t["title"])}</p>
<h1 class="mono">{e(run.id)}</h1>
<p class="mut">{e(generated)}</p>
</header>
<dl>
<dt>{e(t["line"])}</dt><dd>{e(run.line_title)}</dd>
<dt>{e(t["status"])}</dt><dd>{e(run.status)}{outcome}</dd>
<dt>{e(t["started_by"])}</dt><dd>{e(run.triggered_by)}</dd>
<dt>{e(t["started_at"])}</dt><dd>{e(_when(run.started_at))}</dd>
<dt>{e(t["cost"])}</dt><dd>{e(money(run.cost_usd, lang))} / {e(budget)}</dd>
<dt>{e(t["provenance"])}</dt><dd>{e(provenance)}</dd>
</dl>
<h2>{e(t["verify"])}</h2>
{verdict}
<p class="mut">{verify.records} {e(t["records"])} · {e(t["head"])}
<span class="mono hash">{e(verify.head or "-")}</span></p>
<h2>{e(t["the_line"])}</h2>
{from_audit}
<ol class="flow">{flow}</ol>
<h2>{e(t["gates"])}</h2>
{gates}
<h2>{e(t["story"])}</h2>
{withheld}
<ol class="story">{story_items}</ol>
{f"<h2>{e(t['costs'])}</h2>{costs}" if costs else ""}
</body>
</html>
"""
