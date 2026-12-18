"""The line's handlers. Tools are deterministic code; agents ask the model through the engine,
which records, prices and bounds every call. The dossier is untrusted data: it goes in the
prompt as text, never in a section a scripted answer can rely on (compose_prompt)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from magister import MagisterError, StationContext, compose_prompt
from magister.structured import complete_structured, parse_json_model
from pydantic import BaseModel

from .dossier import FILE_NAME, MAX_DOSSIER_CHARS
from .schemas import CrossCheck, Review

M = TypeVar("M", bound=BaseModel)
Handler = Callable[[StationContext], Mapping[str, Any]]

LEGAL_SYSTEM = (
    "You are the legal reviewer of a vendor due diligence. Read the dossier and list the legal "
    "risks: liability caps, termination, data processing, governing law, pending litigation. "
    "Every finding cites the document and page it relies on. Answer with one JSON object: "
    '{"summary": text, "findings": [{"id": "L1", "area": "legal", "severity": "low|medium|'
    'high", "claim": text, "citations": [{"document": id, "page": n}]}]}.'
)
FINANCIAL_SYSTEM = (
    "You are the financial reviewer of a vendor due diligence. Read the annual reports, their "
    "notes and the ratios computed in code, and list the financial risks: revenue trend, "
    "margins, liquidity, leverage, provisions for claims, going concern. Every finding cites "
    "the document and page it relies on. Answer with one JSON object: "
    '{"summary": text, "findings": [{"id": "F1", "area": "financial", "severity": "low|medium|'
    'high", "claim": text, "citations": [{"document": id, "page": n}]}]}.'
)
TECHNICAL_SYSTEM = (
    "You are the technical reviewer of a vendor due diligence. Check certifications and their "
    "dates, the security questionnaire, sub-processors and incident history. Every finding "
    "cites the document and page it relies on. Answer with one JSON object: "
    '{"summary": text, "findings": [{"id": "T1", "area": "technical", "severity": "low|medium|'
    'high", "claim": text, "citations": [{"document": id, "page": n}]}]}.'
)
CROSS_SYSTEM = (
    "You are the inspector of a vendor due diligence. Compare the three approved reviews and "
    "list contradictions between them (one says what another denies) and gaps no review covers. "
    'Answer with one JSON object: {"contradictions": [{"id": "X1", "between": [station ids], '
    '"claim": text, "citations": [{"document": id, "page": n}]}], "gaps": [text], "verdict": '
    '"consistent" or "contradictions_found"}.'
)

REVIEWERS: dict[str, tuple[str, tuple[str, ...]]] = {
    "legal_review": (LEGAL_SYSTEM, ("contract", "annual_report_2025", "annual_report_2024")),
    "financial_review": (FINANCIAL_SYSTEM, ("annual_report_2025", "annual_report_2024")),
    "technical_review": (TECHNICAL_SYSTEM, ("security_questionnaire",)),
}

# Each agent's system message and answer model, for the live budget's worst case.
AGENT_SYSTEMS: dict[str, tuple[str, type[BaseModel]]] = {
    "legal_review": (LEGAL_SYSTEM, Review),
    "financial_review": (FINANCIAL_SYSTEM, Review),
    "technical_review": (TECHNICAL_SYSTEM, Review),
    "cross_check": (CROSS_SYSTEM, CrossCheck),
}


def live_system(system: str, model: type[BaseModel]) -> str:
    """The system message with the answer's JSON Schema (sent to every model, also the
    simulator, so a rehearsal sends what a live run sends)."""
    schema = json.dumps(model.model_json_schema(), separators=(",", ":"))
    return f"{system}\nThe JSON object must validate against this JSON Schema: {schema}"


@dataclass(frozen=True)
class Workspace:
    incoming: Path
    outbox: Path


def _ask(ctx: StationContext, system: str, text: str, model: type[M], repairs: int) -> M:
    prompt = compose_prompt(text, feedback="\n".join(ctx.feedback) or "none")
    answer, _ = complete_structured(
        ctx.llm,
        system=live_system(system, model),
        prompt=prompt,
        parse=lambda t: parse_json_model(t, model),
        repairs=repairs,
    )
    return answer


def _pages_text(intake: Mapping[str, Any], documents: tuple[str, ...]) -> str:
    out = []
    for doc in documents:
        entry = intake["documents"][doc]
        for n, page in enumerate(entry["pages"], start=1):
            out.append(f"[{doc} p.{n}] {page}")
    return "\n".join(out)


def make_handlers(ws: Workspace, *, json_repairs: int = 1) -> dict[str, Handler]:
    """Handlers bound to one workspace. `json_repairs`: how often an agent may ask again for a
    valid JSON answer (each repair is an extra, audited call)."""

    def intake(ctx: StationContext) -> dict[str, Any]:
        raw = (ws.incoming / FILE_NAME).read_text(encoding="utf-8")
        if len(raw) > MAX_DOSSIER_CHARS:
            raise MagisterError(f"the dossier is larger than {MAX_DOSSIER_CHARS} characters")
        data = json.loads(raw)
        if data.get("synthetic") is not True:
            raise MagisterError("this demo line accepts synthetic dossiers only")
        documents = {
            doc: {"title": str(entry["title"]), "pages": [str(p) for p in entry["pages"]]}
            for doc, entry in sorted(data["documents"].items())
        }
        page_sha256 = {
            f"{doc}#{n}": hashlib.sha256(page.encode("utf-8")).hexdigest()
            for doc, entry in documents.items()
            for n, page in enumerate(entry["pages"], start=1)
        }
        return {
            "dossier": {
                "id": str(data["dossier_id"]),
                "vendor": str(data["vendor"]),
                "purpose": str(data["purpose"]),
                "documents": documents,
                "financials": data["financials"],
                "page_sha256": page_sha256,
            }
        }

    def ratios(ctx: StationContext) -> dict[str, Any]:
        fin = ctx.inputs["intake"]["dossier"]["financials"]
        out: dict[str, Any] = {}
        for year, f in sorted(fin.items()):
            out[year] = {
                "operating_margin": round(f["operating_profit"] / f["revenue"], 3),
                "current_ratio": round(f["current_assets"] / f["current_liabilities"], 2),
                "debt_to_equity": round(f["borrowings"] / f["equity"], 2),
            }
        years = sorted(fin)
        growth = fin[years[-1]]["revenue"] / fin[years[0]]["revenue"] - 1
        return {"ratios": {"by_year": out, "revenue_growth": round(growth, 3)}}

    def reviewer(station: str) -> Handler:
        system, documents = REVIEWERS[station]

        def review(ctx: StationContext) -> dict[str, Any]:
            dossier = ctx.inputs["intake"]["dossier"]
            text = f"Vendor: {dossier['vendor']}. {dossier['purpose']}\n" + _pages_text(
                dossier, documents
            )
            if "ratios" in ctx.inputs:
                text += "\nRatios computed in code: " + json.dumps(
                    ctx.inputs["ratios"]["ratios"], sort_keys=True
                )
            answer = _ask(ctx, system, text, Review, json_repairs)
            return {"review": answer.model_dump(mode="json")}

        return review

    def check_citations(ctx: StationContext) -> dict[str, Any]:
        documents = ctx.inputs["intake"]["dossier"]["documents"]
        checked, missing = 0, []
        for station in REVIEWERS:
            for finding in ctx.inputs[station]["review"]["findings"]:
                for c in finding["citations"]:
                    checked += 1
                    pages = documents.get(c["document"], {}).get("pages", [])
                    if not 1 <= c["page"] <= len(pages):
                        missing.append(f"{finding['id']} cites {c['document']} p.{c['page']}")
        if missing:
            raise MagisterError(
                "citations to pages the dossier does not have: " + "; ".join(missing[:5])
            )
        return {"citations": {"checked": checked, "all_cited_pages_exist": True}}

    def cross_check(ctx: StationContext) -> dict[str, Any]:
        reviews = {s: ctx.inputs[s]["review"] for s in REVIEWERS}
        text = "Approved reviews:\n" + json.dumps(reviews, sort_keys=True)
        answer = _ask(ctx, CROSS_SYSTEM, text, CrossCheck, json_repairs)
        return {"cross_check": answer.model_dump(mode="json")}

    def compile_report(ctx: StationContext) -> dict[str, Any]:
        dossier = ctx.inputs["intake"]["dossier"]
        findings = [f for s in REVIEWERS for f in ctx.inputs[s]["review"]["findings"]]
        cross = ctx.inputs["cross_check"]["cross_check"]
        report = {
            "dossier_id": dossier["id"],
            "vendor": dossier["vendor"],
            "findings": findings,
            "open_contradictions": cross["contradictions"],
            "gaps": cross["gaps"],
            "high_severity": sum(1 for f in findings if f["severity"] == "high"),
        }
        ws.outbox.mkdir(parents=True, exist_ok=True)
        path = ws.outbox / f"{dossier['id']}.report.json"
        with path.open("x", encoding="utf-8") as fh:  # never overwrite a filed report
            fh.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
        return {"filed": {"path": path.name, "findings": len(findings)}}

    return {
        "dd.intake": intake,
        "dd.ratios": ratios,
        "dd.legal_review": reviewer("legal_review"),
        "dd.financial_review": reviewer("financial_review"),
        "dd.technical_review": reviewer("technical_review"),
        "dd.check_citations": check_citations,
        "dd.cross_check": cross_check,
        "dd.compile_report": compile_report,
    }
