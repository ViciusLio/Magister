"""xlsx: cached values per sheet with cell addresses (ADR 0026, decision 2).

Runs only inside the isolated extraction process, after `ooxml.prescan`. Needs the
`documents` extra (`openpyxl`, `defusedxml`). openpyxl is told to parse with defusedxml (never
lxml), in read-only mode with cached values only: formulas are never evaluated."""

from __future__ import annotations

import datetime as dt
import io
import os
from typing import Any

from .limits import InputRefused, RunInputs
from .ooxml import prescan

SHEET_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
SPARSE_FACTOR = 20  # cells iterated (empty ones too) per cell allowed: a declared size can lie


def _value(value: Any) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        return repr(value) if not value.is_integer() else str(int(value))
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return str(value)
    return str(value).replace("\r\n", "\n").replace("\n", " / ")


def _formulas_without_value(source: Any) -> int:
    """Formula cells with no cached value (extracted as empty): counted for the flag."""
    from defusedxml.ElementTree import iterparse

    count = 0
    for _, el in iterparse(source, forbid_dtd=True):
        if el.tag == f"{SHEET_NS}c":
            cached = el.find(f"{SHEET_NS}v")
            if el.find(f"{SHEET_NS}f") is not None and (cached is None or not cached.text):
                count += 1
            el.clear()
    return count


def _hidden_columns(column_dimensions: dict[str, Any]) -> set[int]:
    hidden: set[int] = set()
    for attrs in column_dimensions.values():
        if str(attrs.get("hidden", "")).lower() in ("1", "true"):
            low, high = int(attrs.get("min", 0)), int(attrs.get("max", 0))
            hidden.update(range(low, min(high, 16_384) + 1))
    return hidden


def xlsx_text(
    raw: bytes, limits: RunInputs, flags: set[str], budget: int
) -> tuple[str, dict[str, int]]:
    prescan(raw, "xlsx", flags)
    os.environ["OPENPYXL_LXML"] = "False"  # defusedxml, set before openpyxl is imported
    os.environ["OPENPYXL_DEFUSEDXML"] = "True"
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet._reader import WorkSheetParser

    include = limits.hidden_content == "include"
    try:
        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True, keep_links=False)
    except InputRefused:
        raise
    except Exception as exc:
        raise InputRefused(f"the xlsx cannot be read ({type(exc).__name__})") from None
    sheets = wb.worksheets
    if len(sheets) > limits.max_sheets:
        raise InputRefused(
            f"the workbook has {len(sheets)} sheets; this line accepts {limits.max_sheets}"
        )
    cells = 0
    iterated = 0
    size = 0
    out: list[str] = []
    for ws in sheets:
        state = getattr(ws, "sheet_state", "visible")
        hidden_sheet = state != "visible"
        if hidden_sheet:
            flags.add("hidden_sheets")
            if not include:
                continue
        path = ws._worksheet_path
        with wb._archive.open(path) as src:
            missing = _formulas_without_value(src)
        if missing:
            flags.add("formulas_without_cached_value")
        title = ws.title + (" (hidden sheet)" if hidden_sheet else "")
        lines = [f"## Sheet: {title}"]
        with wb._archive.open(path) as src:
            parser = WorkSheetParser(
                src,
                wb.shared_strings,
                data_only=True,
                epoch=wb.epoch,
                date_formats=wb._date_formats,
                timedelta_formats=wb._timedelta_formats,
            )
            hidden_cols: set[int] | None = None
            for row_index, row in parser.parse():
                if hidden_cols is None:
                    hidden_cols = _hidden_columns(parser.column_dimensions)
                    if hidden_cols:
                        flags.add("hidden_columns")
                dims = parser.row_dimensions.get(str(row_index), {})
                row_hidden = str(dims.get("hidden", "")).lower() in ("1", "true")
                if row_hidden:
                    flags.add("hidden_rows")
                    if not include:
                        continue
                for cell in row:
                    iterated += 1
                    if iterated > SPARSE_FACTOR * limits.max_cells:
                        raise InputRefused("the workbook is too large to read")
                    value = cell.get("value")
                    if value is None or value == "":
                        continue
                    column = int(cell["column"])
                    if column in hidden_cols and not include:
                        continue
                    cells += 1
                    if cells > limits.max_cells:
                        raise InputRefused(
                            f"the workbook has more than {limits.max_cells} cells with a value"
                        )
                    line = f"{get_column_letter(column)}{row_index}: {_value(value)}"
                    size += len(line.encode("utf-8")) + 1
                    if size > budget:
                        raise InputRefused(f"the extracted text is larger than {budget} bytes")
                    lines.append(line)
        out.append("\n".join(lines))
    wb.close()
    return "\n\n".join(out), {"sheets": len(sheets), "cells": cells}
