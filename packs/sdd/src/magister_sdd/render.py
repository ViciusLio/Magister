"""The published spec as Markdown: `requirements.md`, `design.md`, `tasks.md` (ADR 0015).

The layout follows the folder convention of AWS Kiro (`.kiro/specs/<name>/` with these three
file names); the content format is Magister's own (ids like REQ-1.AC-2 and T-3, EARS
criteria, task checkboxes), which plain Markdown readers and other spec-driven tools can read.
Text written by models is shown as it was approved, with control characters replaced: these
files are documents for people, never instructions for a tool.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .models import Design, Requirements, Tasks, ears_pattern
from .trace import render_matrix


def _clean(text: str) -> str:
    return "".join(c if c.isprintable() else " " for c in text).strip()


def requirements_md(title: str, reqs: Requirements) -> str:
    out = [f"# Requirements: {_clean(title)}", "", "## Introduction", "", _clean(reqs.introduction)]
    for r in reqs.requirements:
        out += [
            "",
            f"## {r.id}: {_clean(r.title)}",
            "",
            f"**User story:** {_clean(r.user_story)}",
            "",
            "### Acceptance criteria (EARS)",
            "",
        ]
        out += [f"- **{ac.id}** ({ears_pattern(ac.text)}): {_clean(ac.text)}" for ac in r.criteria]
    return "\n".join(out) + "\n"


def design_md(title: str, design: Design) -> str:
    out = [f"# Design: {_clean(title)}", "", "## Overview", "", _clean(design.overview)]
    out += ["", "## Components", ""]
    for c in design.components:
        out.append(
            f"- **{_clean(c.name)}**: {_clean(c.responsibility)} "
            f"(serves {', '.join(c.requirements)}; files {', '.join(c.files)})"
        )
    for heading, items in (
        ("Data", design.data),
        ("Interfaces", design.interfaces),
        ("Risks", design.risks),
    ):
        out += ["", f"## {heading}", ""]
        out += [f"- {_clean(i)}" for i in items] or ["- none"]
    return "\n".join(out) + "\n"


def tasks_md(title: str, tasks: Tasks, matrix: Mapping[str, Any]) -> str:
    """Tasks as a checklist; a task is ticked when every criterion it serves is verified by
    a passing check in this run (the matrix), not when a model says it is done."""
    status = {c["id"]: c["status"] for row in matrix["rows"] for c in row["criteria"]}
    by_req = {row["id"]: [c["id"] for c in row["criteria"]] for row in matrix["rows"]}
    out = [f"# Tasks: {_clean(title)}", ""]
    for t in tasks.tasks:
        served: list[str] = []
        for ref in t.serves:
            served += by_req.get(ref, [ref])
        done = bool(served) and all(status.get(ac) == "verified" for ac in served)
        out.append(f"- [{'x' if done else ' '}] {t.id} {_clean(t.title)}")
        out.append(f"  - Serves: {', '.join(t.serves) or 'none'}")
        out.append(f"  - Depends on: {', '.join(t.depends_on) or 'none'}")
        out.append(f"  - Files: {', '.join(t.files)}")
    return "\n".join(out) + "\n"


def traceability_md(title: str, matrix: Mapping[str, Any]) -> str:
    """The matrix that gate_release showed, as published evidence next to the spec."""
    head = (
        f"# Traceability: {_clean(title)}",
        "",
        "Requirement -> acceptance criterion -> tasks -> files -> check cases, computed by",
        "the line from approved artifacts and check results (no model involved).",
        "",
        "```text",
        render_matrix(matrix),
        "```",
    )
    return "\n".join(head) + "\n"
