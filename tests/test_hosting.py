"""Line discovery for hosts (entry point group `magister.lines`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from magister import LineDef, hosting
from magister.hosting import LineSpec, RunBundle

from .conftest import TOY_LINE


class FakeEP:
    def __init__(self, name: str, value: str, obj: Any) -> None:
        self.name, self.value, self._obj = name, value, obj

    def load(self) -> Any:
        if isinstance(self._obj, Exception):
            raise self._obj
        return self._obj


def spec(name: str) -> LineSpec:
    return LineSpec(
        name=name,
        title=name,
        description="",
        line=LineDef.from_yaml(TOY_LINE),
        simulated=True,
        build=lambda ws: RunBundle(handlers={}, llm=None, initial={}),
    )


def test_discovery_skips_and_reports_broken_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    eps = [
        FakeEP("good", "pkg:good", lambda: spec("good")),
        FakeEP("Bad-Name", "pkg:bad", lambda: spec("Bad-Name")),
        FakeEP("twice", "a:one", lambda: spec("twice")),
        FakeEP("twice", "b:two", lambda: spec("twice")),
        FakeEP("broken", "pkg:broken", ImportError("boom")),
        FakeEP("raises", "pkg:raises", lambda: 1 / 0),
        FakeEP("wrong", "pkg:wrong", lambda: "not a spec"),
        FakeEP("mismatch", "pkg:mismatch", lambda: spec("other")),
    ]
    monkeypatch.setattr(hosting, "entry_points", lambda group: eps)
    lines, problems = hosting.discover_lines()
    assert list(lines) == ["good"]
    assert len(problems) == 6  # one per broken key; "twice" is reported once
    assert any("registered more than once" in p for p in problems)
    assert lines["good"].build(Path(".")).initial == {}
