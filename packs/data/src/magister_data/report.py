"""Self-contained HTML run report: one file, no external assets, light and dark aware."""

from __future__ import annotations

from html import escape
from typing import Any

from magister import Run
from magister import __version__ as magister_version

from .console import describe
from .scenario import ScenarioResult, describe_outcome, facts

_CSS = """
:root { color-scheme: light dark; --bg: #ffffff; --fg: #1b1f24; --muted: #57606a;
  --line: #d0d7de; --card: #f6f8fa; --ok: #1a7f37; --bad: #b42318; --warn: #9a6700;
  --accent: #0b5cad; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #0d1117; --fg: #e6edf3; --muted: #9da7b3; --line: #30363d; --card: #161b22;
    --ok: #4ac26b; --bad: #ff7b72; --warn: #d29922; --accent: #79c0ff; }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg);
  font: 16px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
main { max-width: 72rem; margin: 0 auto; padding: 1.5rem; }
h1 { font-size: 1.6rem; margin: 0 0 .25rem; }
h2 { font-size: 1.2rem; margin: 2rem 0 .5rem; border-bottom: 1px solid var(--line); }
p.lead { font-size: 1.1rem; }
.muted { color: var(--muted); }
.badge { display: inline-block; padding: .1rem .6rem; border-radius: 1rem; font-weight: 600;
  border: 2px solid currentColor; }
.ok { color: var(--ok); } .bad { color: var(--bad); } .warn { color: var(--warn); }
dl.facts { display: grid; grid-template-columns: max-content 1fr; gap: .25rem 1rem;
  background: var(--card); padding: 1rem; border-radius: .5rem; }
dl.facts dt { font-weight: 600; } dl.facts dd { margin: 0; }
table { border-collapse: collapse; width: 100%; margin: .5rem 0; font-size: .95rem; }
caption { text-align: left; color: var(--muted); padding: .25rem 0; }
th, td { border: 1px solid var(--line); padding: .35rem .5rem; text-align: left;
  vertical-align: top; }
th { background: var(--card); }
code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: .85rem;
  word-break: break-all; }
ol.timeline { list-style: none; padding: 0; margin: 0; }
ol.timeline li { padding: .2rem 0; border-bottom: 1px dashed var(--line); }
ol.timeline .tag { display: inline-block; min-width: 6.5rem; font-weight: 600; }
ol.timeline .who { padding-left: 2rem; color: var(--accent); }
a { color: var(--accent); }
"""


def _e(value: Any) -> str:
    return escape(str(value), quote=True)


def _status_class(ok: bool, waiting: bool = False) -> str:
    if waiting:
        return "warn"
    return "ok" if ok else "bad"


def _table(caption: str, headers: list[str], rows: list[list[str]]) -> str:
    head = "".join(f'<th scope="col">{_e(h)}</th>' for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    if not rows:
        body = f'<tr><td colspan="{len(headers)}" class="muted">none</td></tr>'
    return (
        f"<table><caption>{_e(caption)}</caption>"
        f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
    )


def _provenance_text(run: Run) -> str:
    """What was simulated, as the audit chain records it (ADR 0008)."""
    if run.model_simulated and run.people_simulated:
        return "Simulated run (no real model, no real people, synthetic data)."
    model = (
        "simulated model"
        if run.model_simulated
        else "live model (real calls, billed by the provider)"
    )
    people = (
        "simulated people (scripted personas decide at the gates)"
        if run.people_simulated
        else "real people"
    )
    return f"Run with a {model} and {people}, on synthetic data."


def build_report(result: ScenarioResult) -> str:
    f = facts(result)
    run = result.run
    waiting = result.status.value == "awaiting_gate"
    status_cls = _status_class(result.as_expected and result.status.value == "completed", waiting)
    if result.status.value == "rejected" and result.as_expected:
        status_cls = "warn"

    decisions = [
        [
            _e(r.ts[11:19]),
            _e(r.data["gate"]),
            f'<strong class="{"ok" if r.data["decision"] == "approve" else "bad"}">'
            f"{_e(r.data['decision'].upper())}</strong>",
            _e(r.actor),
            _e(r.data.get("note", "")),
        ]
        for r in result.records
        if r.type == "gate.decided"
    ]
    andon = [
        [_e(r.ts[11:19]), _e(describe(r)[1])]
        for r in result.records
        if r.type in ("andon.pulled", "andon.released")
    ]
    llm_rows = [
        [
            _e(r.ts[11:19]),
            _e(r.data["station"]),
            _e(f"{r.data['provider']}/{r.data['model']} {r.data['model_version']}"),
            _e(f"{r.data['tokens_in']} / {r.data['tokens_out']}"),
            _e(f"${r.data['cost_usd']:.4f}"),
        ]
        for r in result.records
        if r.type == "llm.call"
    ]
    artifacts = [
        [
            f"<code>{_e(a.id)}</code>",
            _e(a.status.value),
            _e(a.produced_by),
            _e(a.decided_by or ""),
            f"<code>{_e(a.content_hash)}</code>",
        ]
        for a in sorted(run.artifacts.all(), key=lambda a: a.id)
    ]
    checks: list[list[str]] = []
    verdicts = [a for a in run.artifacts.all() if a.station_id == "inspect"]
    if verdicts:
        latest = max(verdicts, key=lambda a: a.version).payload
        checks = [
            [
                _e(c["id"]),
                _e(c["kind"]),
                f'<strong class="{"ok" if c["passed"] else "bad"}">'
                f"{'PASS' if c['passed'] else 'FAIL'}</strong>",
                _e(c["detail"]),
            ]
            for c in latest["checks"]
        ]
    sources = [
        [
            _e(g.path.name),
            _e(g.branch),
            _e(g.encoding),
            _e(g.rows),
            _e(g.duplicates),
            _e(g.refunds),
        ]
        for g in result.truth.files
    ]

    by_seq: dict[int, list[str]] = {}
    for n in result.narrative:
        by_seq.setdefault(n.after_seq, []).append(
            f'<li class="who"><span class="tag">{_e(n.who)}</span> {_e(n.text)}</li>'
        )
    items: list[str] = list(by_seq.get(-1, []))
    for r in result.records:
        tag, text = describe(r)
        items.append(
            f'<li><span class="muted">{_e(r.ts[11:19])}</span> '
            f'<span class="tag">{_e(tag or "")}</span> {_e(text)}</li>'
        )
        items.extend(by_seq.get(r.seq, []))

    audit_cls = "ok" if result.audit_ok else "bad"
    audit_text = (
        f"verified: {len(result.records)} records, head <code>{_e(result.audit_head)}</code>"
        if result.audit_ok
        else f"FAILED: {_e(result.audit_error)}"
    )
    budget = f"${f['budget_usd']:.4f}" if f["budget_usd"] is not None else "none"
    verify_cmd = f"magister audit verify --db {result.workspace.audit_db} --run {run.id}"

    gates_table = _table(
        "Every decision taken by a human at a gate, with the note left",
        ["Time", "Gate", "Decision", "By", "Note"],
        decisions,
    )
    checks_table = _table(
        "Latest inspector verdict (computed in code; the model only comments)",
        ["Id", "Kind", "Result", "Detail"],
        checks,
    )
    andon_table = _table("Stop-the-line events", ["Time", "Event"], andon)
    llm_table = _table(
        "Every model call recorded in the audit chain",
        ["Time", "Station", "Model", "Tokens in / out", "Cost"],
        llm_rows,
    )
    artifacts_table = _table(
        "Content-addressed artifacts of this run (SHA-256 of canonical JSON)",
        ["Id", "Status", "Produced by", "Decided by", "SHA-256"],
        artifacts,
    )
    sources_table = _table(
        "Synthetic daily exports generated for this run",
        ["File", "Branch", "Encoding", "Rows", "Duplicates", "Refunds"],
        sources,
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>Magister run report: {_e(run.id)}</title>
<style>{_CSS}</style>
</head>
<body>
<main>
<header>
<h1>Retail sales consolidation: run report</h1>
<p class="muted">{_e(_provenance_text(run))}
Run <code>{_e(run.id)}</code>, Magister {_e(magister_version)}.</p>
<p class="lead"><span class="badge {status_cls}">{_e(f["status"].replace("_", " "))}</span>
{_e(describe_outcome(result))}</p>
</header>

<section aria-labelledby="summary">
<h2 id="summary">Summary</h2>
<dl class="facts">
<dt>Persona</dt><dd>{_e(result.persona)} (validator <code>{_e(result.validator)}</code>)</dd>
<dt>Chaos</dt><dd>{"cost spike injected" if result.chaos else "off"}</dd>
<dt>Seed</dt><dd>{_e(result.seed)}</dd>
<dt>Line</dt><dd>{_e(run.line.name)} v{_e(run.line.version)}</dd>
<dt>Final status</dt><dd>{_e(f["status"])} (expected for this persona: {_e(f["expected"])})</dd>
<dt>Published</dt><dd>{"yes" if f["published"] else "no"}</dd>
<dt>Model cost</dt><dd>${f["cost_usd"]:.4f} over {_e(f["llm_calls"])} calls (budget {budget})</dd>
<dt>Gate decisions</dt><dd>{_e(f["gate_decisions"])}</dd>
<dt>Andon events</dt><dd>{_e(f["andon_events"])}</dd>
<dt>Audit chain</dt><dd><strong class="{audit_cls}">{audit_text}</strong></dd>
<dt>Verify yourself</dt><dd><code>{_e(verify_cmd)}</code></dd>
<dt>Ground truth</dt><dd>net revenue {_e(f["truth_net_revenue"])}, {_e(f["truth_refunds"])}
refund rows, {_e(f["truth_duplicates"])} duplicated rows</dd>
</dl>
</section>

<section aria-labelledby="gates">
<h2 id="gates">Gate decisions</h2>
{gates_table}
</section>

<section aria-labelledby="inspector">
<h2 id="inspector">Inspector checks</h2>
{checks_table}
</section>

<section aria-labelledby="andon">
<h2 id="andon">Andon</h2>
{andon_table}
</section>

<section aria-labelledby="cost">
<h2 id="cost">Model calls and cost</h2>
{llm_table}
</section>

<section aria-labelledby="timeline">
<h2 id="timeline">Timeline</h2>
<ol class="timeline">
{"".join(items)}
</ol>
</section>

<section aria-labelledby="artifacts">
<h2 id="artifacts">Artifacts</h2>
{artifacts_table}
</section>

<section aria-labelledby="sources">
<h2 id="sources">Source exports</h2>
{sources_table}
</section>
</main>
</body>
</html>
"""
