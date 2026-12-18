"""The intake limits and what check_citations proves (docs/usecases/parallel-agents.md)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from magister import MagisterError

from magister_dd import dossier
from magister_dd.handlers import Workspace, make_handlers


def _handlers(tmp_path: Path, data: dict[str, Any]) -> dict[str, Any]:
    ws = Workspace(incoming=tmp_path / "in", outbox=tmp_path / "out")
    ws.incoming.mkdir()
    (ws.incoming / dossier.FILE_NAME).write_text(json.dumps(data), encoding="utf-8")
    return make_handlers(ws)


def _ctx(**inputs: Any) -> Any:
    return SimpleNamespace(inputs=inputs, feedback=[])


def test_a_section_above_its_limit_stops_the_run_at_intake_naming_it(tmp_path: Path) -> None:
    data = dossier.build()
    page = "x" * 5_000
    data["documents"]["security_questionnaire"]["pages"] += [page] * 13  # > 60 KB
    handlers = _handlers(tmp_path, data)
    with pytest.raises(MagisterError, match=r"technical reviewer's section .* above its limit"):
        handlers["dd.intake"](_ctx())


def test_a_dossier_with_too_many_pages_is_refused(tmp_path: Path) -> None:
    data = dossier.build()
    data["documents"]["annexes"] = {"title": "Annexes", "pages": ["p"] * 300}
    with pytest.raises(MagisterError, match="pages, above 300"):
        _handlers(tmp_path, data)["dd.intake"](_ctx())


def _review(document: str, page: int, quote: str) -> dict[str, Any]:
    cite = {"document": document, "page": page, "quote": quote}
    finding = {"id": "L1", "area": "legal", "severity": "high", "claim": "c", "citations": [cite]}
    return {"review": {"summary": "s", "findings": [finding]}}


def _check(tmp_path: Path, legal: dict[str, Any]) -> dict[str, Any]:
    handlers = _handlers(tmp_path, dossier.build())
    intake = handlers["dd.intake"](_ctx())
    empty = {"review": {"summary": "s", "findings": []}}
    out: dict[str, Any] = handlers["dd.check_citations"](
        _ctx(intake=intake, legal_review=legal, financial_review=empty, technical_review=empty)
    )
    return out


def test_a_quote_that_is_not_on_its_page_is_refused(tmp_path: Path) -> None:
    misquoted = _review("contract", 2, "The cap does not apply to data protection.")
    with pytest.raises(MagisterError, match="does not contain the quoted passage"):
        _check(tmp_path, misquoted)


def test_a_verbatim_quote_passes_and_the_result_says_what_it_does_not_prove(
    tmp_path: Path,
) -> None:
    out = _check(tmp_path, _review("contract", 2, "The cap also applies to breaches"))
    assert out["citations"]["all_quotes_found_on_their_page"] is True
    assert out["citations"]["proves_claims_are_right"] is False


@pytest.mark.parametrize("quote", [" " * 12, "\n\t" * 6, "   ab      ", "ab"])
def test_a_quote_must_have_content(quote: str) -> None:
    from pydantic import ValidationError

    from magister_dd.schemas import Citation

    with pytest.raises(ValidationError):
        Citation(document="contract", page=1, quote=quote)
    assert Citation(document="contract", page=1, quote="  twelve months  ").quote
