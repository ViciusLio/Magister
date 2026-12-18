"""Deterministic consistency checks and the document that `publish` writes.

Pure functions, no model and no I/O: the same inputs always give the same report and the same
document, so `publish` can rebuild both and refuse any difference from what a person approved.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from magister.audit import sha256_hex

from .schemas import Acceptance, Clarifications, Request, Spec

# Versioned id of the published JSON document. Part of the approved hash: change it (and the
# version) whenever the document's shape changes, so consumers can tell formats apart.
SPEC_FORMAT = "magister-spec/spec@1"

# Words that mark something left open. Matched as whole words, case-insensitive, in every
# requirement, criterion, summary and out-of-scope line (English and Italian).
OPEN_MARKERS = ("TODO", "TBD", "FIXME", "DA DEFINIRE", "DA CHIARIRE")
_OPEN = re.compile(
    r"(?<![\w])(?:"
    + "|".join(re.escape(m).replace(r"\ ", r"\s+") for m in OPEN_MARKERS)
    + r")(?!\w)",
    re.IGNORECASE,
)
_URL = re.compile(r"(?i)\b(?:[a-z][a-z0-9+.\-]{1,15}://|www\.)\S+")
_MD_SPECIAL = re.compile(r"([\\`*_\[\]|~])")  # emphasis, code, links, tables, strikethrough
_MD_LEADING = re.compile(r"^(\s*)([#+\-=]|\d+[.)])")  # headings, lists when a text starts a line


def open_markers(text: str) -> list[str]:
    """The open markers found in a text, as written."""
    return [m.group(0) for m in _OPEN.finditer(text)]


def _problem(code: str, detail: str) -> dict[str, str]:
    return {"code": code, "detail": detail}


def check(clarify: Clarifications, spec: Spec, acceptance: Acceptance) -> list[dict[str, str]]:
    """Every problem found, in a stable order. An empty list means the checks pass.

    - every clarification item is resolved (answered, or its assumption accepted);
    - requirement ids and criterion ids are unique;
    - every requirement has at least one criterion;
    - every criterion names an existing requirement;
    - no open marker (TODO, TBD, ...) is left in the spec or the criteria.
    """
    problems: list[dict[str, str]] = []
    for item in clarify.items:
        if not item.resolved:
            problems.append(
                _problem("open_question", f"{item.id} is neither answered nor accepted")
            )
    for rid, n in sorted(Counter(r.id for r in spec.requirements).items()):
        if n > 1:
            problems.append(_problem("duplicate_requirement", f"{rid} appears {n} times"))
    for cid, n in sorted(Counter(c.id for c in acceptance.criteria).items()):
        if n > 1:
            problems.append(_problem("duplicate_criterion", f"{cid} appears {n} times"))
    requirement_ids = {r.id for r in spec.requirements}
    covered = {c.requirement for c in acceptance.criteria}
    for r in spec.requirements:
        if r.id not in covered:
            problems.append(_problem("uncovered_requirement", f"{r.id} has no criterion"))
    for c in acceptance.criteria:
        if c.requirement not in requirement_ids:
            problems.append(
                _problem("orphan_criterion", f"{c.id} names {c.requirement}, which does not exist")
            )
    texts: list[tuple[str, str]] = [("summary", spec.summary), ("title", spec.title)]
    texts += [(r.id, r.text) for r in spec.requirements]
    texts += [(f"out of scope #{n + 1}", t) for n, t in enumerate(spec.out_of_scope)]
    texts += [(c.id, f"{c.given}\n{c.when}\n{c.then}") for c in acceptance.criteria]
    for where, text in texts:
        found = open_markers(text)
        if found:
            problems.append(_problem("open_marker", f"{where} still says {found[0]!r}"))
    return problems


def summary(problems: list[dict[str, str]]) -> str:
    """A short, stable summary: counts per kind, then the first problem of each kind."""
    if not problems:
        return "the report says failed, but the checks find nothing (was it edited?)"
    by_code: dict[str, list[str]] = {}
    for p in problems:
        by_code.setdefault(p["code"], []).append(p["detail"])
    return "; ".join(
        f"{len(details)} {code.replace('_', ' ')} (e.g. {details[0]})"
        for code, details in by_code.items()
    )


def uncovered(spec: Spec, acceptance: Acceptance) -> list[str]:
    """Requirement ids that no criterion names (used by the careful persona)."""
    covered = {c.requirement for c in acceptance.criteria}
    return [r.id for r in spec.requirements if r.id not in covered]


def build_document(
    run_id: str, request: Request, clarify: Clarifications, spec: Spec, acceptance: Acceptance
) -> dict[str, Any]:
    """The exact JSON document `publish` writes. Reviewed (with its hash) at gate_spec."""
    clarifications = []
    for item in clarify.items:
        if item.answer is not None:
            resolution, text = "answered", item.answer
        elif item.accept_assumption:
            resolution, text = "assumption accepted", item.proposed_assumption
        else:
            resolution, text = "open", ""
        clarifications.append(
            {"id": item.id, "question": item.question, "resolution": resolution, "text": text}
        )
    requirements = []
    for r in spec.requirements:
        requirements.append(
            {
                "id": r.id,
                "priority": r.priority,
                "text": r.text,
                "acceptance_criteria": [
                    {"id": c.id, "given": c.given, "when": c.when, "then": c.then}
                    for c in acceptance.criteria
                    if c.requirement == r.id
                ],
            }
        )
    return {
        "format": SPEC_FORMAT,
        "key": request.key,
        "request_title": request.title,
        "title": spec.title,
        "summary": spec.summary,
        "requirements": requirements,
        "out_of_scope": list(spec.out_of_scope),
        "clarifications": clarifications,
        "source": {"file": request.source_file, "sha256": request.source_sha256},
        "run_id": run_id,
        "produced_by": "magister-spec: AI drafts, reviewed by people at four gates",
    }


def document_sha256(document: dict[str, Any]) -> str:
    return sha256_hex(document)


def _md(text: str) -> str:
    """Untrusted text made inert in Markdown: URLs become code spans, HTML and Markdown
    syntax is escaped, control characters dropped. The JSON file keeps the text as written."""
    text = "".join(ch if ch.isprintable() or ch == "\n" else " " for ch in text)
    out: list[str] = []
    at = 0
    for m in _URL.finditer(text):
        out.append(_escape(text[at : m.start()]))
        out.append("`" + m.group(0).replace("`", "'") + "`")
        at = m.end()
    out.append(_escape(text[at:]))
    return _MD_LEADING.sub(r"\1\\\2", "".join(out).replace("\n", " "))


def _escape(text: str) -> str:
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return _MD_SPECIAL.sub(r"\\\1", text).replace("@", "&#64;")


def render_markdown(document: dict[str, Any]) -> str:
    """The Markdown page for a wiki, rendered deterministically from the approved document."""
    d = document
    lines = [
        f"# {_md(d['key'])}: {_md(d['title'])}",
        "",
        f"_Request: {_md(d['request_title'])}. Source file {_md(d['source']['file'])}, "
        f"sha256 {d['source']['sha256'][:16]}. Run {_md(d['run_id'])}._",
        "",
        "## Summary",
        "",
        _md(d["summary"]),
        "",
        "## Requirements",
        "",
    ]
    for r in d["requirements"]:
        lines.append(f"### {_md(r['id'])} ({_md(r['priority'])})")
        lines.append("")
        lines.append(_md(r["text"]))
        lines.append("")
        for c in r["acceptance_criteria"]:
            lines.append(f"- **{_md(c['id'])}**")
            lines.append(f"  - Given {_md(c['given'])}")
            lines.append(f"  - When {_md(c['when'])}")
            lines.append(f"  - Then {_md(c['then'])}")
        lines.append("")
    if d["out_of_scope"]:
        lines += ["## Out of scope", ""]
        lines += [f"- {_md(t)}" for t in d["out_of_scope"]]
        lines.append("")
    lines += ["## Clarifications", ""]
    for q in d["clarifications"]:
        lines.append(f"- **{_md(q['id'])}** {_md(q['question'])}")
        lines.append(f"  - {_md(q['resolution'])}: {_md(q['text'])}")
    lines.append("")
    lines.append(f"_{_md(d['produced_by'])}._")
    return "\n".join(lines) + "\n"
