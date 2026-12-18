"""The hiring round as a hosted line (entry point group `magister.lines`, ADR 0006/0010).

There are no personas here: real people decide at the gates through the Control Room.
`hiring_round` uses the simulated model and synthetic data. `hiring_round_live` is the same
line with the real model the host gives it; a host exposes it only when its configuration opts
it in (the Control Room's `live_lines`). Both use synthetic candidates only: the candidates
tool refuses a pool that is not marked synthetic.
"""

from __future__ import annotations

from pathlib import Path

from magister import MagisterError
from magister.hosting import LineSpec, RunBundle
from magister.llm import LLMAdapter

from . import generator
from .demo import load_hiring_line
from .handlers import Workspace, make_handlers
from .schemas import Lang
from .script import simulated_model

NAME = "hiring_round"
LIVE_NAME = "hiring_round_live"
SEED = 7
LANG: Lang = "en"
# The live line's budget bounds, chosen from what it sends (it is propose-only, high-risk under
# AI Act Annex III 4(a), so they are set here on purpose, not left to the LineSpec defaults).
# Its input is always the generated round (LANG, SEED); the largest request is `evidence`
# (system with JSON Schema, plus every profile): twice it, rounded up, checked by
# tests/test_hr_line_budget.py. Each AI station asks once and may repair its JSON once.
LIVE_PROMPT_BYTES = 18_000
LIVE_ASKS_PER_RUN = 1
LIVE_JSON_REPAIRS = 1

_COMMON = (
    "Propose-only hiring round on synthetic, pseudonymised candidates. Reference "
    "implementation, NOT a compliant product: recruitment AI is high-risk under the EU AI Act "
    "(Annex III 4(a)). Three gates: the criteria, the shortlist (a person edits the empty form "
    "with the decision and reasons, a second person approves) and the interview kit. Nothing "
    "ranks, scores or rejects a candidate; only approved criteria can be used downstream."
)
DESCRIPTION = (
    _COMMON + " Simulated model: the first draft has criterion C5 (a top-ranked university); "
    "a rejection note naming 'C5' gets a draft without it. The first kit has question Q2 about "
    "origin; a rejection note naming 'Q2' removes it, and publish refuses it anyway."
)
LIVE_DESCRIPTION = (
    _COMMON + " REAL model chosen by the server configuration: every call is billed and "
    "bounded by the run budget and the provider cap."
)


def _workspace(root: Path) -> Workspace:
    return Workspace(incoming=root / "incoming", outbox=root / "outbox")


def build(root: Path) -> RunBundle:
    ws = _workspace(root)
    data = generator.write(ws.incoming, LANG, SEED)
    return RunBundle(
        handlers=make_handlers(ws),
        llm=simulated_model(data),  # stateful: one per run
        initial={"round_id": generator.ROUND_ID, "lang": LANG},
    )


def build_live(root: Path, llm: LLMAdapter) -> RunBundle:
    ws = _workspace(root)
    generator.write(ws.incoming, LANG, SEED)
    return RunBundle(
        handlers=make_handlers(ws, json_repairs=LIVE_JSON_REPAIRS),
        llm=llm,
        initial={"round_id": generator.ROUND_ID, "lang": LANG},
    )


def _needs_a_model(root: Path) -> RunBundle:
    raise MagisterError(f"{LIVE_NAME} needs a real model from the host (build_live)")


def hiring_round() -> LineSpec:
    return LineSpec(
        name=NAME,
        title="Hiring round (HR, propose-only)",
        description=DESCRIPTION,
        line=load_hiring_line(),
        simulated=True,
        build=build,
    )


def hiring_round_live() -> LineSpec:
    return LineSpec(
        name=LIVE_NAME,
        title="Hiring round (HR, propose-only, live model)",
        description=LIVE_DESCRIPTION,
        line=load_hiring_line(),
        simulated=False,
        build=_needs_a_model,
        build_live=build_live,
        live_prompt_bytes=LIVE_PROMPT_BYTES,
        live_asks_per_run=LIVE_ASKS_PER_RUN,
        live_json_repairs=LIVE_JSON_REPAIRS,
    )
