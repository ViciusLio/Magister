from __future__ import annotations

import csv
import io
import os
from collections.abc import Callable
from pathlib import Path

import pytest
from magister import RunStatus

from magister_data import handlers, run_scenario
from magister_data.handlers import parse_amount, safe_cell, write_files_atomically
from magister_data.scenario import ScenarioResult

MILANO = "milano_2026-11-02.csv"


def edit_cell(row: int, column: int, value: str) -> Callable[[Path], None]:
    """Replace one cell of the Milano export (UTF-8, comma-separated)."""

    def apply(incoming: Path) -> None:
        path = incoming / MILANO
        rows = list(csv.reader(io.StringIO(path.read_text(encoding="utf-8"))))
        rows[row][column] = value
        buffer = io.StringIO()
        csv.writer(buffer, lineterminator="\r\n").writerows(rows)
        path.write_text(buffer.getvalue(), encoding="utf-8")

    return apply


def failed_station(result: ScenarioResult) -> tuple[str, str]:
    failed = [r for r in result.records if r.type == "station.failed"]
    assert len(failed) == 1
    return failed[0].data["station"], failed[0].data["error"]


@pytest.mark.parametrize(
    "amount", ["9e999999", "Infinity", "-Infinity", "NaN", "1e3", "12345678.00", "0x10", ""]
)
def test_hostile_amounts_fail_transform_cleanly(tmp_path: Path, amount: str) -> None:
    result = run_scenario(tmp_path, persona="careful", prepare_incoming=edit_cell(2, 5, amount))
    assert result.status is RunStatus.FAILED and result.audit_ok
    station, error = failed_station(result)
    assert station == "transform"
    assert "not a plain decimal" in error or "out of range" in error
    assert not result.workspace.staging.exists() and not result.published


def test_amount_bounds() -> None:
    assert parse_amount("-12.5", "f") == parse_amount(" -12.50 ", "f")
    assert parse_amount("999999.99", "f") > 0
    for bad in ("9e999999", "Infinity", "nan", "1000000.01", "1_000", "12,50", "--1"):
        with pytest.raises(ValueError):
            parse_amount(bad, "f")


def test_long_fields_and_too_many_rows_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    long = run_scenario(
        tmp_path / "a", persona="careful", prepare_incoming=edit_cell(1, 3, "x" * 500)
    )
    assert long.status is RunStatus.FAILED
    assert failed_station(long)[0] == "ingest"

    monkeypatch.setattr(handlers, "MAX_ROWS_PER_FILE", 5)
    many = run_scenario(tmp_path / "b", persona="careful")
    assert many.status is RunStatus.FAILED
    assert "more than 5 rows" in failed_station(many)[1]


def test_formula_cells_are_neutralised_in_every_written_csv(tmp_path: Path) -> None:
    formula = '=HYPERLINK("http://evil.example","x")'
    result = run_scenario(tmp_path, persona="careful", prepare_incoming=edit_cell(1, 3, formula))
    assert result.status is RunStatus.COMPLETED
    for path in (
        result.workspace.staging / "sales_clean.csv",
        result.workspace.published / "sales_clean.csv",
    ):
        cells = [c for row in csv.reader(path.open(encoding="utf-8")) for c in row]
        assert "'" + formula in cells and formula not in cells
        assert all(not c.startswith(("=", "+", "@")) for c in cells)
        assert any(c.startswith("-") and c[1:2].isdigit() for c in cells)  # refunds stay numeric


def test_safe_cell() -> None:
    assert safe_cell("=1+1") == "'=1+1"
    assert safe_cell("@SUM(A1)") == "'@SUM(A1)"
    assert safe_cell("+33 123") == "'+33 123"
    assert safe_cell("\tcmd") == "'\tcmd"
    assert (
        safe_cell("-2.40") == "-2.40"
        and safe_cell(-3) == -3
        and safe_cell("Cornetto") == "Cornetto"
    )
    assert safe_cell("-1+cmd") == "'-1+cmd"


def test_atomic_writes_leave_nothing_behind_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_replace = os.replace
    calls = {"n": 0}

    def flaky(src: str | Path, dst: str | Path) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    with pytest.raises(OSError, match="disk full"):
        write_files_atomically(tmp_path / "out", {"a.csv": b"a", "b.json": b"b"})
    assert list((tmp_path / "out").iterdir()) == []

    monkeypatch.setattr(os, "replace", real_replace)
    write_files_atomically(tmp_path / "out", {"a.csv": b"a", "b.json": b"b"})
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["a.csv", "b.json"]


def test_failed_publication_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_replace = os.replace

    def fail_second_publish(src: str | Path, dst: str | Path) -> None:
        if Path(dst).name == "catalogue.json":
            raise OSError("disk full")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_second_publish)
    result = run_scenario(tmp_path, persona="careful")
    assert result.status is RunStatus.FAILED
    assert failed_station(result)[0] == "catalogue"
    assert list(result.workspace.published.iterdir()) == []
