"""The retail line as a hosted line (entry point group `magister.lines`, ADR 0006).

Unlike `magister demo data`, there are no personas: real people decide at the gates through the
Control Room. The model is simulated and the data synthetic, so the run is flagged simulated.
"""

from __future__ import annotations

from pathlib import Path

from magister import SimulatedLLM
from magister.hosting import LineSpec, RunBundle

from .generator import generate
from .handlers import make_handlers
from .scenario import load_line, load_script

NAME = "retail_sales"
SEED = 7

DESCRIPTION = (
    "Consolidates synthetic daily sales exports from three branches (simulated model, no API "
    "keys). Three gates: the data-quality profile, the cleaning rules and the publication. "
    "The first rules proposal hides an error: rule R5 drops negative amounts, which are "
    "refunds. The simulated agent revises the rules only if a rejection note at gate_rules "
    "says the negative rows are refunds (the words 'are refunds' must appear). A deterministic "
    "reconcile check blocks publication if the clean data disagrees with the sources."
)


def build(workspace: Path) -> RunBundle:
    """Generate the exports in a new workspace and bind handlers and a fresh model to it."""
    generate(workspace / "incoming", seed=SEED)
    return RunBundle(
        handlers=make_handlers(workspace),
        llm=SimulatedLLM(load_script()),  # stateful: one per run
        initial={"incoming_dir": "incoming", "staging_dir": "staging", "publish_dir": "published"},
    )


def retail_sales() -> LineSpec:
    return LineSpec(
        name=NAME,
        title="Retail sales consolidation",
        description=DESCRIPTION,
        line=load_line(),
        simulated=True,
        build=build,
    )
