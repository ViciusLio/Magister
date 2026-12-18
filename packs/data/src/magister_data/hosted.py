"""The retail line as a hosted line (entry point group `magister.lines`, ADR 0006).

Unlike `magister demo data`, there are no personas: real people decide at the gates through the
Control Room. `retail_sales` uses the simulated model and synthetic data. `retail_sales_live`
(ADR 0010) is the same line with the real model the host gives it; a host exposes it only when
its configuration opts it in (the Control Room's `live_lines`).
"""

from __future__ import annotations

from pathlib import Path

from magister import MagisterError, SimulatedLLM
from magister.hosting import LineSpec, RunBundle
from magister.llm import LLMAdapter

from .budget import ASKS_PER_RUN, prompt_bytes
from .generator import generate
from .handlers import make_handlers
from .scenario import load_line, load_script

NAME = "retail_sales"
LIVE_NAME = "retail_sales_live"
SEED = 7
LIVE_JSON_REPAIRS = 1  # as `magister demo data --live`

DESCRIPTION = (
    "Consolidates synthetic daily sales exports from three branches (simulated model, no API "
    "keys). Three gates: the data-quality profile, the cleaning rules and the publication. "
    "The first rules proposal hides an error: rule R5 drops negative amounts, which are "
    "refunds. The simulated agent revises the rules only if a rejection note at gate_rules "
    "says the negative rows are refunds (the words 'are refunds' must appear). A deterministic "
    "reconcile check blocks publication if the clean data disagrees with the sources."
)


INITIAL = {"incoming_dir": "incoming", "staging_dir": "staging", "publish_dir": "published"}

LIVE_DESCRIPTION = (
    "Consolidates synthetic daily sales exports from three branches with a REAL model chosen by "
    "the server configuration: every call is billed by the provider and bounded by the run "
    "budget and the provider cap. Same three gates as retail_sales; a real model need not "
    "repeat the planted rule-R5 mistake. A deterministic reconcile check still blocks "
    "publication if the clean data disagrees with the sources."
)


def build(workspace: Path) -> RunBundle:
    """Generate the exports in a new workspace and bind handlers and a fresh model to it."""
    generate(workspace / "incoming", seed=SEED)
    return RunBundle(
        handlers=make_handlers(workspace),
        llm=SimulatedLLM(load_script()),  # stateful: one per run
        initial=dict(INITIAL),
    )


def build_live(workspace: Path, llm: LLMAdapter) -> RunBundle:
    """The same run with the host's real model adapter; agents may ask once to repair JSON."""
    generate(workspace / "incoming", seed=SEED)
    return RunBundle(
        handlers=make_handlers(workspace, json_repairs=LIVE_JSON_REPAIRS),
        llm=llm,
        initial=dict(INITIAL),
    )


def resume(workspace: Path, llm: LLMAdapter | None) -> RunBundle:
    """Bind a restored run to its existing workspace (ADR 0013): nothing is generated again.
    The simulated line gets a fresh simulator (the engine skips the answers already given);
    the live variant gets the host's adapter."""
    if not workspace.is_dir():
        raise MagisterError("the run's workspace is gone")
    if llm is None:
        return RunBundle(
            handlers=make_handlers(workspace), llm=SimulatedLLM(load_script()), initial={}
        )
    return RunBundle(
        handlers=make_handlers(workspace, json_repairs=LIVE_JSON_REPAIRS), llm=llm, initial={}
    )


def _needs_a_model(workspace: Path) -> RunBundle:
    raise MagisterError(f"{LIVE_NAME} needs a real model from the host (build_live)")


def retail_sales() -> LineSpec:
    return LineSpec(
        name=NAME,
        title="Retail sales consolidation",
        description=DESCRIPTION,
        line=load_line(),
        simulated=True,
        build=build,
        resume=resume,
    )


def retail_sales_live() -> LineSpec:
    """The live variant. Registered through `magister.lines`, hosted only when opted in."""
    return LineSpec(
        name=LIVE_NAME,
        title="Retail sales consolidation (live model)",
        description=LIVE_DESCRIPTION,
        line=load_line(),
        simulated=False,
        build=_needs_a_model,
        build_live=build_live,
        live_prompt_bytes=prompt_bytes(),
        live_asks_per_run=ASKS_PER_RUN,
        live_json_repairs=LIVE_JSON_REPAIRS,
        resume=resume,
    )
