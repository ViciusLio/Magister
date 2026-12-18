"""The spec line as a hosted line (entry point group `magister.lines`, ADR 0006 and 0010).

No personas here: real people decide at the gates through the Control Room. Each run gets a
new workspace with the packaged sample request SHOP-311 in its inbox and an empty outbox.
`change_request_spec` uses the simulated model; `change_request_spec_live` (ADR 0010) is the
same line with the real model the host gives it, hosted only when the server configuration
names it in `live_lines`.
"""

from __future__ import annotations

from pathlib import Path

from magister import MagisterError, SimulatedLLM
from magister.hosting import LineSpec, RunBundle
from magister.llm import LLMAdapter

from .budget import ASKS_PER_RUN, prompt_bytes
from .demo import LIVE_JSON_REPAIRS, copy_sample, line_definition
from .handlers import Workspace, make_handlers
from .stories import DEFAULT_SAMPLE, STORIES

NAME = "change_request_spec"
LIVE_NAME = "change_request_spec_live"

DESCRIPTION = (
    "Turns change request SHOP-311 (a Jira-like export) into an approved, testable "
    "specification (simulated model, no API keys; no model-written code is executed). Four "
    "gates: answer the clarification questions by editing them (a second person approves the "
    "edit), the requirements, the acceptance criteria, and the final document with its "
    "consistency report. The simulated model writes the full spec only if the edit answers "
    "Q1 starting with 'The last 36 months' and Q3 starting with 'Yes'; with open questions "
    "it writes TODOs. Its first criteria leave R4 untested; they are revised only if a "
    "rejection note names R4. A deterministic check refuses to publish an incomplete spec "
    "whatever the gates say."
)
LIVE_DESCRIPTION = (
    "Turns change request SHOP-311 into an approved, testable specification with a REAL model "
    "chosen by the server configuration: every call is billed by the provider and bounded by "
    "the run budget and the provider cap. Same four gates as change_request_spec; no "
    "model-written code is executed. A deterministic check still refuses to publish an "
    "incomplete spec."
)


def _workspace(root: Path) -> tuple[Workspace, dict[str, str]]:
    ws = Workspace(inbox=root / "inbox", outbox=root / "outbox")
    name = copy_sample(DEFAULT_SAMPLE, ws.inbox)
    return ws, {"request_file": name}


def build(workspace: Path) -> RunBundle:
    ws, initial = _workspace(workspace)
    return RunBundle(
        handlers=make_handlers(ws),
        llm=SimulatedLLM(dict(STORIES[DEFAULT_SAMPLE].script)),  # stateful: one per run
        initial=initial,
    )


def build_live(workspace: Path, llm: LLMAdapter) -> RunBundle:
    ws, initial = _workspace(workspace)
    return RunBundle(
        handlers=make_handlers(ws, json_repairs=LIVE_JSON_REPAIRS), llm=llm, initial=initial
    )


def _needs_a_model(workspace: Path) -> RunBundle:
    raise MagisterError(f"{LIVE_NAME} needs a real model from the host (build_live)")


def change_request_spec() -> LineSpec:
    return LineSpec(
        name=NAME,
        title="Change request to approved specification",
        description=DESCRIPTION,
        line=line_definition(),
        simulated=True,
        build=build,
    )


def change_request_spec_live() -> LineSpec:
    """The live variant. Registered through `magister.lines`, hosted only when opted in."""
    return LineSpec(
        name=LIVE_NAME,
        title="Change request to approved specification (live model)",
        description=LIVE_DESCRIPTION,
        line=line_definition(),
        simulated=False,
        build=_needs_a_model,
        build_live=build_live,
        live_prompt_bytes=prompt_bytes(),
        live_asks_per_run=ASKS_PER_RUN,
        live_json_repairs=LIVE_JSON_REPAIRS,
    )
