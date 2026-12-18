"""The flagship line as a hosted line (entry point group `magister.lines`, ADR 0006/0010).

Simulated model only: real people decide every plan gate, the end gate and the release in the
Control Room, and with `demo_pace_ms` the workers of each wave are seen working at once. No live
variant yet: the host's per-kind bounds need the kinds' system message sizes
(`factory_budget.KIND_SYSTEM_BYTES`), which `LineSpec` cannot carry today.
"""

from __future__ import annotations

from pathlib import Path

from magister.hosting import LineSpec, RunBundle

from .factory import make_factory_handlers
from .factory_demo import copy_repo, load_factory_line
from .factory_script import TICKET, simulated_model

NAME = "orchestrated_change"
DESCRIPTION = (
    "The factory that built Magister (ADR 0025). A deterministic master plans ticket REP-21 "
    "(CSV export for a toy report module) in rounds: two spec writers, then two coders and two "
    "test writers AT THE SAME TIME, then a fix and two reviews on another provider. A "
    "supervisor checks every wave; it advises, it decides nothing. You approve every plan "
    "before any worker runs, the Architect approves the whole change with every message behind "
    "it (artifacts not opened are recorded), and the release writes a pull request to a local "
    "outbox. Simulated model: in round 2 the supervisor finds that the export tests miss the "
    "empty-report case, and the master plans a fix. Nothing runs model-written code."
)


def build(root: Path) -> RunBundle:
    return RunBundle(
        handlers=make_factory_handlers(copy_repo(root)),
        llm=simulated_model(),  # stateful: one per run
        initial={"ticket": TICKET},
    )


def orchestrated_change() -> LineSpec:
    return LineSpec(
        name=NAME,
        title="The factory that built Magister (master and workers)",
        description=DESCRIPTION,
        line=load_factory_line(),
        simulated=True,
        build=build,
    )
