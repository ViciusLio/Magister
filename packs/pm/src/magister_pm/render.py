"""Markdown and HTML of the published report. Every model-written string is escaped.

The HTML is one self-contained file: no script, no external resource, a strict CSP meta tag.
"""

from __future__ import annotations

import html
import re
from typing import Any

from .models import Claim, RaidItem, StakeholderReport

_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]<>#+!|~&])")
_RAG_COLOUR = {"green": "#1b7f3b", "amber": "#b26a00", "red": "#b3261e"}
_LEVEL = {"low": 1, "medium": 2, "high": 3}


def md(text: str) -> str:
    """Escape Markdown and HTML specials and flatten line breaks, so text stays text."""
    return _MD_SPECIAL.sub(r"\\\1", " ".join(text.split()))


def esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def _claim_md(c: Claim) -> str:
    refs = ", ".join(c.tickets)
    return f"- {md(c.text)} ({refs})" if refs else f"- {md(c.text)}"


def render_markdown(
    *,
    project: str,
    as_of: str,
    report: StakeholderReport,
    draft: dict[str, Any],
    raid: list[RaidItem],
    figures: dict[str, float],
    grounding: dict[str, Any],
) -> str:
    lines = [
        f"# {md(project)}: weekly status, {as_of}",
        "",
        f"**Status: {report.rag.upper()}**. {md(report.headline.text)} "
        f"({', '.join(report.headline.tickets)})",
        "",
        "## Key points",
        *(_claim_md(c) for c in report.key_points),
    ]
    if report.asks:
        lines += ["", "## Decisions and help needed", *(_claim_md(c) for c in report.asks)]
    lines += ["", "## Status detail", ""]
    lines += [f"{md(draft['headline']['text'])} ({', '.join(draft['headline']['tickets'])})", ""]
    lines += [_claim_md(Claim.model_validate(c)) for c in draft["claims"]]
    lines += [
        "",
        "## RAID log",
        "",
        "| Type | Item | P | I | Owner | Mitigation | Evidence |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in raid:
        lines.append(
            f"| {r.category} | {md(r.title)}: {md(r.description)} | {r.probability} | {r.impact} "
            f"| {md(r.owner_role)} | {md(r.mitigation)} | {', '.join(r.evidence)} |"
        )
    lines += ["", "## Figures", ""]
    lines += [f"- {k}: {v:g}" for k, v in sorted(figures.items())]
    lines += [
        "",
        f"_Grounding check: {grounding['checked']}. Every number and ticket above was "
        "compared with the Jira export by a deterministic check._",
        "",
    ]
    return "\n".join(lines)


def _claim_html(c: Claim) -> str:
    refs = ", ".join(esc(k) for k in c.tickets)
    return f"<li>{esc(c.text)} <span class=refs>({refs})</span></li>"


def render_html(
    *,
    project: str,
    as_of: str,
    report: StakeholderReport,
    draft: dict[str, Any],
    raid: list[RaidItem],
    figures: dict[str, float],
    burn_up: list[dict[str, Any]],
    grounding: dict[str, Any],
) -> str:
    colour = _RAG_COLOUR[report.rag]
    top = max([int(b["scope_points"]) for b in burn_up] + [1])
    bars = "".join(
        f"<g><rect x='{20 + i * 70}' y='{130 - 120 * b['scope_points'] / top:.0f}' width='24' "
        f"height='{120 * b['scope_points'] / top:.0f}' fill='#c9d4e3'/>"
        f"<rect x='{46 + i * 70}' y='{130 - 120 * b['done_points'] / top:.0f}' width='24' "
        f"height='{120 * b['done_points'] / top:.0f}' fill='#2f5d9e'/>"
        f"<text x='{46 + i * 70}' y='146' font-size='10' text-anchor='middle'>W{esc(b['week'])}"
        "</text></g>"
        for i, b in enumerate(burn_up)
    )
    width = 40 + 70 * len(burn_up)
    raid_rows = "".join(
        f"<tr><td>{esc(r.category)}</td><td><b>{esc(r.title)}</b><br>{esc(r.description)}</td>"
        f"<td class=lvl{_LEVEL[r.probability]}>{esc(r.probability)}</td>"
        f"<td class=lvl{_LEVEL[r.impact]}>{esc(r.impact)}</td><td>{esc(r.owner_role)}</td>"
        f"<td>{esc(r.mitigation)}</td><td>{esc(', '.join(r.evidence))}</td></tr>"
        for r in raid
    )
    detail = "".join(_claim_html(Claim.model_validate(c)) for c in draft["claims"])
    fig = "".join(f"<tr><td>{esc(k)}</td><td>{v:g}</td></tr>" for k, v in sorted(figures.items()))
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">
<title>{esc(project)}: weekly status {esc(as_of)}</title>
<style>
body{{font:15px/1.5 system-ui,sans-serif;max-width:900px;margin:2rem auto;padding:0 1rem;color:#1b1f24}}
h1{{font-size:1.5rem}} h2{{font-size:1.1rem;margin-top:2rem;border-bottom:1px solid #d0d7de}}
.rag{{display:inline-block;padding:.15rem .7rem;border-radius:1rem;color:#fff;font-weight:600;background:{colour}}}
table{{border-collapse:collapse;width:100%;font-size:.9rem}} td,th{{border:1px solid #d0d7de;padding:.35rem .5rem;vertical-align:top;text-align:left}}
.refs{{color:#57606a;font-size:.85rem}} .lvl3{{color:#b3261e;font-weight:600}} .lvl2{{color:#b26a00}} .lvl1{{color:#1b7f3b}}
.note{{color:#57606a;font-size:.85rem}}
</style></head><body>
<h1>{esc(project)}: weekly status, {esc(as_of)}</h1>
<p><span class=rag>{esc(report.rag.upper())}</span> {esc(report.headline.text)}
<span class=refs>({esc(", ".join(report.headline.tickets))})</span></p>
<h2>Key points</h2><ul>{"".join(_claim_html(c) for c in report.key_points)}</ul>
<h2>Decisions and help needed</h2><ul>{"".join(_claim_html(c) for c in report.asks) or "<li>None this week.</li>"}</ul>
<h2>Burn-up (story points)</h2>
<svg role="img" aria-label="Burn-up: scope and completed story points per week" width="{width}" height="156" viewBox="0 0 {width} 156">{bars}</svg>
<p class=note>Light: total scope. Dark: completed.</p>
<h2>Status detail</h2><p>{esc(draft["headline"]["text"])}</p><ul>{detail}</ul>
<h2>RAID log</h2>
<table><tr><th>Type</th><th>Item</th><th>Prob.</th><th>Impact</th><th>Owner</th><th>Mitigation</th><th>Evidence</th></tr>{raid_rows}</table>
<h2>Figures</h2><table>{fig}</table>
<p class=note>Grounding check: {esc(grounding["checked"])}. Every number and ticket key above was compared with the Jira export by a deterministic check; whether a ticket supports a sentence was judged by the project manager who approved it.</p>
</body></html>
"""
