"""ADR 0023, Architect decision B: a restored run must route to the models it started with."""

from __future__ import annotations

from magister import LineDef, SimulatedLLM
from magister.engine import RestoredRun, RunBinding, RunStatus

from .conftest import TOY_LINE
from .test_run_state import ANSWERS, Site, World, _ended_reason, _only, _start, site  # noqa: F401

ROUTED = TOY_LINE.replace(
    "{id: draft, kind: agent, handler: draft}",
    "{id: draft, kind: agent, handler: draft, model: small}",
)


class Moved(World):
    """The host comes back with a simulator whose `small` resolves to another model."""

    def rebind(self, restored: RestoredRun) -> RunBinding:
        self.binds.append(restored)
        return RunBinding(
            handlers=self.handlers(), llm=SimulatedLLM({"draft": ANSWERS}, model="sim-2")
        )


def test_the_same_routing_restores(site: Site) -> None:  # noqa: F811
    world, line = World(), LineDef.from_yaml(ROUTED)
    first, store, _ = site.engine()
    run = _start(first, line, world)
    assert store.records(run.id)[0].data["model_routing"]["draft"]["model"] == "sim-1:small"
    second, _, _ = site.engine()
    assert second.restore(world.rebind).restored == [run.id]
    assert _only(second).status is RunStatus.AWAITING_GATE


def test_a_changed_routing_ends_the_run_at_restore(site: Site) -> None:  # noqa: F811
    line = LineDef.from_yaml(ROUTED)
    first, _, _ = site.engine()
    run = _start(first, line, World())
    reason = _ended_reason(site, Moved(), run.id)
    assert "model routing differs" in reason


def test_a_line_without_the_fields_restores_as_before(site: Site) -> None:  # noqa: F811
    world, line = World(), LineDef.from_yaml(TOY_LINE)
    first, store, _ = site.engine()
    run = _start(first, line, world)
    assert "model_routing" not in store.records(run.id)[0].data
    second, _, _ = site.engine()
    assert second.restore(Moved().rebind).restored == [run.id]  # nothing routed: nothing to check
