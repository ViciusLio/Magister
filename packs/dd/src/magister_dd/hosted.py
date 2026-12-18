"""The due diligence as a hosted line (entry point group `magister.lines`, ADR 0006/0010).

There are no personas here: real people decide at the gates through the Control Room.
`vendor_due_diligence` uses the simulated model and the synthetic dossier. Its live variant is
the same line with the real model router the host gives it; a host exposes it only when its
configuration opts it in (the Control Room's `live_lines`).
"""

from __future__ import annotations

from pathlib import Path

from magister import MagisterError
from magister.hosting import LineSpec, RunBundle
from magister.llm import LLMAdapter

from . import dossier
from .budget import ASKS_PER_RUN, prompt_bytes, station_prompt_bytes
from .demo import load_dd_line, load_evaluated_line
from .handlers import Workspace, make_handlers
from .script import simulated_model

NAME = "vendor_due_diligence"
LIVE_NAME = "vendor_due_diligence_live"
EVALUATED_NAME = "vendor_due_diligence_evaluated"
LIVE_JSON_REPAIRS = 1

_COMMON = (
    "Vendor due diligence on a synthetic dossier: legal, financial and technical reviewer "
    "agents work AT THE SAME TIME (a parallel group, ADR 0016), then a person approves their "
    "reviews, a code check verifies every citation, an inspector looks for contradictions, a "
    "person approves the findings, and the report is filed. The citation check proves only that "
    "each cited page exists and holds the quoted passage, not that the claim is right."
)
DESCRIPTION = (
    _COMMON + " Simulated model: the first financial review misses a provision for a pending "
    "claim the legal review cites, and the technical review cites a page that does not exist. "
    "Reject at gate_reviews with a note that names the provision and T3: the three reviewers "
    "run again together. Approve instead, and the citation check stops the line."
)
EVALUATED_DESCRIPTION = (
    "The same due diligence with an automatic evaluator before the first gate (ADR 0027): the "
    "citation check, code with no model, reads each review before a person does. A review that "
    "cites a page the dossier does not have is sent back to its reviewer at once, with the "
    "check's note, at most once. Simulated model: the technical review cites page 5 of a "
    "three-page questionnaire and is sent back automatically; its second attempt cites page 3. "
    "At gate_reviews you see every attempt, the check's notes and a diff, all bound to your "
    "decision. The check does not prove a claim is right: the financial review still misses the "
    "provision for the pending claim the legal review cites. Reject with a note that names the "
    "provision: the three reviewers run again, each with a fresh automatic check."
)
LIVE_DESCRIPTION = (
    _COMMON + " REAL models chosen by the server configuration (legal and financial on the "
    "large tier, the others on small): every call is billed and bounded by the run budget and "
    "the provider cap; the three reviewers' worst case is reserved before they start."
)


def _workspace(root: Path) -> Workspace:
    return Workspace(incoming=root / "incoming", outbox=root / "outbox")


def build(root: Path) -> RunBundle:
    ws = _workspace(root)
    dossier.write(ws.incoming)
    return RunBundle(
        handlers=make_handlers(ws),
        llm=simulated_model(),  # stateful: one per run
        initial={"dossier_id": dossier.DOSSIER_ID},
    )


def build_live(root: Path, llm: LLMAdapter) -> RunBundle:
    ws = _workspace(root)
    dossier.write(ws.incoming)
    return RunBundle(
        handlers=make_handlers(ws, json_repairs=LIVE_JSON_REPAIRS),
        llm=llm,
        initial={"dossier_id": dossier.DOSSIER_ID},
    )


def build_evaluated(root: Path) -> RunBundle:
    ws = _workspace(root)
    dossier.write(ws.incoming)
    return RunBundle(
        handlers=make_handlers(ws),
        llm=simulated_model(evaluated=True),  # stateful: one per run
        initial={"dossier_id": dossier.DOSSIER_ID},
    )


def _needs_a_model(root: Path) -> RunBundle:
    raise MagisterError(f"{LIVE_NAME} needs a real model from the host (build_live)")


def vendor_due_diligence() -> LineSpec:
    return LineSpec(
        name=NAME,
        title="Vendor due diligence (three agents in parallel)",
        description=DESCRIPTION,
        line=load_dd_line(),
        simulated=True,
        build=build,
    )


def vendor_due_diligence_live() -> LineSpec:
    return LineSpec(
        name=LIVE_NAME,
        title="Vendor due diligence (three agents in parallel, live models)",
        description=LIVE_DESCRIPTION,
        line=load_dd_line(),
        simulated=False,
        build=_needs_a_model,
        build_live=build_live,
        live_prompt_bytes=prompt_bytes(),
        live_station_prompt_bytes=station_prompt_bytes(),
        live_asks_per_run=ASKS_PER_RUN,
        live_json_repairs=LIVE_JSON_REPAIRS,
    )


def vendor_due_diligence_evaluated() -> LineSpec:
    return LineSpec(
        name=EVALUATED_NAME,
        title="Vendor due diligence, checked before review (automatic evaluator)",
        description=EVALUATED_DESCRIPTION,
        line=load_evaluated_line(),
        simulated=True,
        build=build_evaluated,
    )
