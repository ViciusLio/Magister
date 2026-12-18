from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from magister_pm.generator import generate
from magister_pm.grounding import Grounds
from magister_pm.loader import Export, load_export
from magister_pm.metrics import compute_metrics
from magister_pm.models import dump


@pytest.fixture
def inbox(tmp_path: Path) -> Path:
    generate(tmp_path / "inbox")
    return tmp_path / "inbox"


@pytest.fixture
def export(inbox: Path) -> Export:
    return load_export(inbox)


@pytest.fixture
def metrics(export: Export) -> dict[str, Any]:
    assert export.previous is not None
    return compute_metrics(
        export, previous_scope=(set(export.previous.scope_keys), export.previous.scope_points)
    )


@pytest.fixture
def grounds(export: Export, metrics: dict[str, Any]) -> Grounds:
    return Grounds.build((dump(t) for t in export.tickets), metrics, dump(export.project))
