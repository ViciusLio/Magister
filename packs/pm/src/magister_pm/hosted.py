"""The weekly status line as a hosted line (entry point group `magister.lines`, ADR 0006).

There are no personas here: real people decide at the gates through the Control Room.
`pm_weekly_status` uses the simulated model and a synthetic project. `pm_weekly_status_live`
(ADR 0010) is the same line with the real model the host gives it; a host exposes it only when
its configuration opts it in (the Control Room's `live_lines`).
"""

from __future__ import annotations

from pathlib import Path

from magister import MagisterError
from magister.hosting import LineSpec, RunBundle
from magister.llm import LLMAdapter

from .budget import ASKS_PER_RUN, prompt_bytes
from .generator import DEFAULT_SEED, generate
from .handlers import make_handlers
from .scenario import INITIAL, load_line
from .sim import build_llm

NAME = "pm_weekly_status"
LIVE_NAME = "pm_weekly_status_live"
LIVE_JSON_REPAIRS = 1

DESCRIPTION = (
    "Weekly status of a synthetic software project (simulated model, no API keys): Jira-like "
    "export, deterministic metrics, a status draft and a RAID log, then a deterministic grounding "
    "check, a stakeholder summary and an outbox publication. The first draft claims green, quotes "
    "a wrong number and cites a ticket that does not exist, and the first RAID log has items "
    "without evidence: reject at gate_report with a note saying the statements are not grounded "
    "(the word 'grounded' must appear) and the agent revises. Approve instead, and "
    "grounding_check stops the line."
)
LIVE_DESCRIPTION = (
    "The same line with a REAL model chosen by the server configuration: every call is billed by "
    "the provider and bounded by the run budget and the provider cap. A real model need not "
    "repeat the planted mistakes. The deterministic grounding check still stops any text whose "
    "numbers or ticket keys the export does not support."
)


def build(workspace: Path) -> RunBundle:
    generate(workspace / "inbox", seed=DEFAULT_SEED)
    return RunBundle(
        handlers=make_handlers(workspace),
        llm=build_llm(workspace / "inbox"),  # stateful: one per run
        initial=dict(INITIAL),
    )


def build_live(workspace: Path, llm: LLMAdapter) -> RunBundle:
    generate(workspace / "inbox", seed=DEFAULT_SEED)
    return RunBundle(
        handlers=make_handlers(workspace, json_repairs=LIVE_JSON_REPAIRS),
        llm=llm,
        initial=dict(INITIAL),
    )


def _needs_a_model(workspace: Path) -> RunBundle:
    raise MagisterError(f"{LIVE_NAME} needs a real model from the host (build_live)")


def pm_weekly_status() -> LineSpec:
    return LineSpec(
        name=NAME,
        title="Weekly project status",
        description=DESCRIPTION,
        line=load_line(),
        simulated=True,
        build=build,
    )


def pm_weekly_status_live() -> LineSpec:
    """The live variant. Registered through `magister.lines`, hosted only when opted in."""
    return LineSpec(
        name=LIVE_NAME,
        title="Weekly project status (live model)",
        description=LIVE_DESCRIPTION,
        line=load_line(),
        simulated=False,
        build=_needs_a_model,
        build_live=build_live,
        live_prompt_bytes=prompt_bytes(),
        live_asks_per_run=ASKS_PER_RUN,
        live_json_repairs=LIVE_JSON_REPAIRS,
    )
