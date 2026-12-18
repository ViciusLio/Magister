"""The line's handlers. Tools are deterministic code; agents ask the model through the engine,
which records, prices and bounds every call. The dossier is untrusted data: it goes in the
prompt as text, never in a section a scripted answer can rely on (compose_prompt)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from magister import MagisterError, StationContext, compose_prompt, parallel_safe
from magister.engine import AnyHandler
from magister.evaluation import EvaluationContext, notes_text
from magister.structured import complete_structured, parse_json_model
from pydantic import BaseModel

from .dossier import (
    CROSS_CHECK_LIMIT,
    FILE_NAME,
    MAX_DOSSIER_BYTES,
    MAX_DOSSIER_PAGES,
    SECTION_LIMITS,
)
from .schemas import CrossCheck, Review

M = TypeVar("M", bound=BaseModel)
Handler = Callable[[StationContext], Mapping[str, Any]]

_CITE = (
    "Every finding cites the document and page it relies on and quotes the passage it relies "
    "on, verbatim (a short exact excerpt of that page). "
)
_SHAPE = (
    'Answer with one JSON object: {{"summary": text, "findings": [{{"id": "{p}1", "area": '
    '"{area}", "severity": "low|medium|high", "claim": text, "citations": [{{"document": id, '
    '"page": n, "quote": text}}]}}]}}.'
)
LEGAL_SYSTEM = (
    "You are the legal reviewer of a vendor due diligence. Read the dossier and list the legal "
    "risks: liability caps, termination, data processing, governing law, pending litigation. "
    + _CITE
    + _SHAPE.format(p="L", area="legal")
)
FINANCIAL_SYSTEM = (
    "You are the financial reviewer of a vendor due diligence. Read the annual reports, their "
    "notes and the ratios computed in code, and list the financial risks: revenue trend, "
    "margins, liquidity, leverage, provisions for claims, going concern. "
    + _CITE
    + _SHAPE.format(p="F", area="financial")
)
TECHNICAL_SYSTEM = (
    "You are the technical reviewer of a vendor due diligence. Check certifications and their "
    "dates, the security questionnaire, sub-processors and incident history. "
    + _CITE
    + _SHAPE.format(p="T", area="technical")
)
CROSS_SYSTEM = (
    "You are the inspector of a vendor due diligence. Compare the three approved reviews and "
    "list contradictions between them (one says what another denies) and gaps no review covers. "
    'Answer with one JSON object: {"contradictions": [{"id": "X1", "between": [station ids], '
    '"claim": text, "citations": [{"document": id, "page": n, "quote": text}]}], "gaps": '
    '[text], "verdict": "consistent" or "contradictions_found"}.'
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
    sections = {"feedback": "\n".join(ctx.feedback) or "none"}
    if ctx.evaluation is not None:  # ADR 0027: an automatic retry, with the check's notes
        sections["evaluation"] = notes_text(ctx.evaluation)
    prompt = compose_prompt(text, **sections)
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


def reviewer_text(dossier: Mapping[str, Any], station: str, ratios: Any = None) -> str:
    """What a reviewer is asked about: its own sections of the dossier (and the ratios)."""
    _, documents = REVIEWERS[station]
    text = f"Vendor: {dossier['vendor']}. {dossier['purpose']}\n" + _pages_text(dossier, documents)
    if ratios is not None:
        text += "\nRatios computed in code: " + json.dumps(ratios, sort_keys=True)
    return text


def citation_problems(
    dossier: Mapping[str, Any], reviews: Sequence[Mapping[str, Any]]
) -> list[dict[str, str]]:
    """Every citation that does not check out, as check-report problems (`code`, `detail`):
    a page the dossier does not have, or a quoted passage not on its page, verbatim. It proves
    nothing about whether the passage supports the claim."""
    documents = dossier["documents"]
    problems: list[dict[str, str]] = []
    for review in reviews:
        for finding in review["findings"]:
            for c in finding["citations"]:
                pages = documents.get(c["document"], {}).get("pages", [])
                where = f"{finding['id']} cites {c['document']} p.{c['page']}"
                if not 1 <= c["page"] <= len(pages):
                    problems.append(
                        {
                            "code": "citation_page_missing",
                            "detail": f"{where}, a page the dossier does not have",
                        }
                    )
                elif c["quote"] not in pages[c["page"] - 1]:
                    problems.append(
                        {
                            "code": "quote_not_on_page",
                            "detail": f"{where}, which does not contain the quoted passage",
                        }
                    )
    return problems


def make_handlers(ws: Workspace, *, json_repairs: int = 1) -> dict[str, AnyHandler]:
    """Handlers bound to one workspace. `json_repairs`: how often an agent may ask again for a
    valid JSON answer (each repair is an extra, audited call)."""

    def intake(ctx: StationContext) -> dict[str, Any]:
        raw = (ws.incoming / FILE_NAME).read_bytes()
        if len(raw) > MAX_DOSSIER_BYTES:
            raise MagisterError(f"the dossier is larger than {MAX_DOSSIER_BYTES} bytes")
        data = json.loads(raw.decode("utf-8"))
        if data.get("synthetic") is not True:
            raise MagisterError("this demo line accepts synthetic dossiers only")
        documents = {
            doc: {"title": str(entry["title"]), "pages": [str(p) for p in entry["pages"]]}
            for doc, entry in sorted(data["documents"].items())
        }
        pages = sum(len(entry["pages"]) for entry in documents.values())
        if pages > MAX_DOSSIER_PAGES:
            raise MagisterError(f"the dossier has {pages} pages, above {MAX_DOSSIER_PAGES}")
        page_sha256 = {
            f"{doc}#{n}": hashlib.sha256(page.encode("utf-8")).hexdigest()
            for doc, entry in documents.items()
            for n, page in enumerate(entry["pages"], start=1)
        }
        dossier = {
            "id": str(data["dossier_id"]),
            "vendor": str(data["vendor"]),
            "purpose": str(data["purpose"]),
            "documents": documents,
            "financials": data["financials"],
            "page_sha256": page_sha256,
        }
        for station, limit in SECTION_LIMITS.items():  # nothing is cut silently
            size = len(reviewer_text(dossier, station).encode("utf-8"))
            if size > limit:
                raise MagisterError(
                    f"the {station.removesuffix('_review')} reviewer's section of the dossier "
                    f"is {size} bytes, above its limit of {limit}: split the dossier"
                )
        return {"dossier": dossier}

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
        system, _ = REVIEWERS[station]

        @parallel_safe  # uses only its context; no state shared between calls (ADR 0016 rule 6)
        def review(ctx: StationContext) -> dict[str, Any]:
            ratios = ctx.inputs["ratios"]["ratios"] if "ratios" in ctx.inputs else None
            text = reviewer_text(ctx.inputs["intake"]["dossier"], station, ratios)
            answer = _ask(ctx, system, text, Review, json_repairs)
            review_out = answer.model_dump(mode="json")
            # Checked in code, next to the review, so the person at gate_reviews sees it before
            # deciding (check_citations repeats it after the gate and stops the line).
            problems = citation_problems(ctx.inputs["intake"]["dossier"], [review_out])
            return {
                "review": review_out,
                "report": {"check": "citations", "passed": not problems, "problems": problems},
            }

        return review

    def check_citations(ctx: StationContext) -> dict[str, Any]:
        """Proves that every cited document and page exists and that each quoted passage is on
        that page, verbatim. It does not prove that the passage supports the claim, that the
        claim is right, or that a review found everything that matters: the gates do."""
        reviews = [ctx.inputs[station]["review"] for station in REVIEWERS]
        checked = sum(len(f["citations"]) for r in reviews for f in r["findings"])
        wrong = [p["detail"] for p in citation_problems(ctx.inputs["intake"]["dossier"], reviews)]
        if wrong:
            raise MagisterError("citations that do not check out: " + "; ".join(wrong[:5]))
        return {
            "citations": {
                "checked": checked,
                "all_cited_pages_exist": True,
                "all_quotes_found_on_their_page": True,
                "proves_claims_are_right": False,
            }
        }

    def cross_check(ctx: StationContext) -> dict[str, Any]:
        reviews = {s: ctx.inputs[s]["review"] for s in REVIEWERS}
        text = "Approved reviews:\n" + json.dumps(reviews, sort_keys=True)
        if len(text.encode("utf-8")) > CROSS_CHECK_LIMIT:
            raise MagisterError(
                f"the approved reviews are above the inspector's limit of {CROSS_CHECK_LIMIT} bytes"
            )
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

    @parallel_safe  # runs in each reviewer's branch (ADR 0016 rule 6); reads only its context
    def citations_check(ctx: EvaluationContext) -> list[dict[str, str]]:
        """The automatic evaluator of the evaluated line (ADR 0027): the same citation check,
        on a reviewer's attempt before gate_reviews. Its problems go back to the reviewer as
        notes; it approves nothing."""
        return citation_problems(ctx.inputs["intake"]["dossier"], [ctx.attempt["review"]])

    return {
        "dd.intake": intake,
        "dd.ratios": ratios,
        "dd.legal_review": reviewer("legal_review"),
        "dd.financial_review": reviewer("financial_review"),
        "dd.technical_review": reviewer("technical_review"),
        "dd.check_citations": check_citations,
        "dd.citations_check": citations_check,
        "dd.cross_check": cross_check,
        "dd.compile_report": compile_report,
    }
