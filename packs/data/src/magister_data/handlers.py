"""Station handlers of the 'Retail sales consolidation' line.

Tools are plain deterministic Python (csv + decimal). Agents compute facts in Python, ask the
model for a structured JSON answer, and validate it before it becomes an artifact. The
inspector never trusts the producers: it recomputes revenue from the raw exports itself.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import tempfile
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, TypeVar

from magister import StationContext, compose_prompt
from magister.engine import Handler
from magister.structured import complete_structured
from pydantic import BaseModel

from .generator import KNOWN_EXPORTS
from .schemas import (
    CANONICAL_COLUMNS,
    DropExactDuplicates,
    DropNegativeAmounts,
    FlagRefunds,
    InspectorNote,
    MapColumns,
    NormaliseDecimalComma,
    ParseDates,
    ProfileFindings,
    RuleSet,
    TestSuite,
    parse_model_json,
)

M = TypeVar("M", bound=BaseModel)

CLEAN_FILE = "sales_clean.csv"
_EXPORT_NAME = re.compile(r"^([a-z]+)_(\d{4}-\d{2}-\d{2})\.csv$")
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DMY = re.compile(r"^\d{2}/\d{2}/\d{4}$")
_COMMA_DECIMAL = re.compile(r"^-?\d+,\d+$")
_NEGATIVE = re.compile(r"^-\d")

# Input bounds: exports are untrusted data, so size and values are capped before use.
MAX_FILES = 500
MAX_FILE_BYTES = 5_000_000
MAX_ROWS_PER_FILE = 50_000
MAX_COLUMNS = 50
MAX_FIELD_CHARS = 200
MAX_ABS_AMOUNT = Decimal("1000000")
MAX_ABS_QTY = 10_000
_AMOUNT = re.compile(r"^-?[0-9]{1,9}(\.[0-9]{1,2})?$")  # cents at most: never rounded
_QTY = re.compile(r"^-?[0-9]{1,6}$")
_FORMULA_CHARS = "=+-@\uff1d\uff0b\uff0d\uff20"  # ASCII and full-width = + - @
# A formula can start the cell, follow leading blanks/TAB/CR, or follow a separator or line
# break inside the cell (for a consumer that splits on ';' or ignores quotes).
_RISKY = re.compile(
    rf"(^|[;,\t\r\n])[ \t\r]*[{re.escape(_FORMULA_CHARS)}]|^[\t\r]"
)  # re.escape: inside [...] an unescaped "+-@" would be a range that includes the digits
_PLAIN_NUMBER = re.compile(r"^-?[0-9]+(\.[0-9]+)?$")


def parse_amount(text: str, file: str) -> Decimal:
    """A plain decimal with a dot and at most two decimals, within MAX_ABS_AMOUNT.

    No exponents, inf/nan, thousands separators or sub-cent values: anything else is a
    ValueError, so totals are exact and never depend on rounding.
    """
    value = text.strip()
    if not _AMOUNT.match(value):
        raise ValueError(f"{file}: amount {value[:40]!r} is not a plain decimal")
    amount = Decimal(value)
    if abs(amount) > MAX_ABS_AMOUNT:
        raise ValueError(f"{file}: amount {value!r} is out of range")
    return amount


def parse_qty(text: str, file: str) -> int:
    value = text.strip()
    if not _QTY.match(value) or abs(int(value)) > MAX_ABS_QTY:
        raise ValueError(f"{file}: quantity {value[:40]!r} is not a sane integer")
    return int(value)


def safe_cell(value: Any) -> Any:
    """Neutralise spreadsheet formulas (OWASP CSV injection): risky text gets a leading quote.

    Every cell is also quoted on output (csv.QUOTE_ALL), so `x;=1+1;y` stays one cell even for
    a consumer that splits on ';'. Plain numbers such as `-2.40` are left as they are.
    """
    if not isinstance(value, str) or _PLAIN_NUMBER.match(value) or not _RISKY.search(value):
        return value
    return "'" + value


def write_files_atomically(folder: Path, contents: Mapping[str, bytes]) -> None:
    """Write every file or none: temp files first, then renames; clean up on any failure."""
    folder.mkdir(parents=True, exist_ok=True)
    temps: dict[str, Path] = {}
    done: list[Path] = []
    try:
        for name, data in contents.items():
            fd, tmp_name = tempfile.mkstemp(prefix=f".{name}.", dir=folder)
            temps[name] = Path(tmp_name)
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
        for name, tmp_path in temps.items():
            target = folder / name
            os.replace(tmp_path, target)
            done.append(target)
    except BaseException:
        for path in [*temps.values(), *done]:
            path.unlink(missing_ok=True)
        raise


def live_system(system: str, model: type[BaseModel]) -> str:
    """The system message a real model gets: the instructions plus the answer's JSON Schema."""
    schema = json.dumps(model.model_json_schema(), separators=(",", ":"))
    return f"{system}\nThe JSON object must validate against this JSON Schema: {schema}"


def _ask(ctx: StationContext, system: str, prompt: str, model: type[M], repairs: int) -> M:
    """Ask for a JSON answer and validate it. With repairs (real models), the JSON Schema of
    the answer is added to the instructions and an invalid answer may be repaired; the
    simulator path (repairs=0) sends exactly the prompts its script was written for."""
    if repairs:
        system = live_system(system, model)
    answer, _ = complete_structured(
        ctx.llm,
        system=system,
        prompt=prompt,
        parse=lambda text: parse_model_json(text, model),
        repairs=repairs,
    )
    return answer


def _dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False)


def _feedback_sections(feedback: list[str]) -> dict[str, str]:
    """Human notes go in their own prompt section, apart from the (untrusted) data."""
    if not feedback:
        return {}
    notes = "\n".join(f"- {n}" for n in feedback)
    return {"feedback": f"A human validator rejected an earlier attempt. Their notes:\n{notes}"}


# ------------------------------------------------------------------- ingest
def workspace_folder(root: Path, ctx: StationContext, key: str) -> Path:
    """Folders travel in the run's initial data as names relative to the workspace root, so
    the audit chain does not depend on where the workspace lives."""
    rel = Path(str(ctx.initial[key]))
    if rel.is_absolute() or not rel.parts or ".." in rel.parts:
        raise ValueError(f"{key} must be a relative folder name inside the workspace")
    return root / rel


def ingest(ctx: StationContext, *, root: Path) -> Mapping[str, Any]:
    """Read every daily export as text: detect encoding and delimiter, interpret nothing else."""
    source = workspace_folder(root, ctx, "incoming_dir")
    files: list[dict[str, Any]] = []
    paths = sorted(source.glob("*.csv"))
    if len(paths) > MAX_FILES:
        raise ValueError(f"too many exports ({len(paths)} > {MAX_FILES})")
    for path in paths:
        match = _EXPORT_NAME.match(path.name)
        if not match or path.is_symlink() or not path.is_file():
            raise ValueError(f"unexpected entry in the incoming folder: {path.name[:80]!r}")
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ValueError(f"{path.name} is larger than {MAX_FILE_BYTES} bytes")
        data = path.read_bytes()
        try:
            text, encoding = data.decode("utf-8"), "utf-8"
        except UnicodeDecodeError:
            text, encoding = data.decode("latin-1"), "latin-1"
        text = text.removeprefix("﻿")
        first = text.split("\n", 1)[0]
        delimiter = ";" if first.count(";") > first.count(",") else ","
        rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
        if not rows:
            raise ValueError(f"{path.name} is empty")
        if len(rows) - 1 > MAX_ROWS_PER_FILE:
            raise ValueError(f"{path.name} has more than {MAX_ROWS_PER_FILE} rows")
        for line, row in enumerate(rows, start=1):
            if len(row) > MAX_COLUMNS or any(len(cell) > MAX_FIELD_CHARS for cell in row):
                raise ValueError(f"{path.name}: line {line} has too many or too long fields")
        files.append(
            {
                "file": path.name,
                "branch": match.group(1),
                "day": match.group(2),
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
                "encoding": encoding,
                "delimiter": delimiter,
                "header": rows[0],
                "rows": rows[1:],
            }
        )
    if not files:
        raise ValueError(f"no CSV exports found in {source.name}")
    return {
        "exports": {
            "files": files,
            "file_count": len(files),
            "row_count": sum(len(f["rows"]) for f in files),
        }
    }


# ------------------------------------------------------------------ profile
def profile_stats(exports: Mapping[str, Any]) -> dict[str, Any]:
    per_file: list[dict[str, Any]] = []
    for f in exports["files"]:
        rows: list[list[str]] = f["rows"]
        values = [v.strip() for r in rows for v in r]
        per_file.append(
            {
                "file": f["file"],
                "encoding": f["encoding"],
                "delimiter": f["delimiter"],
                "header": f["header"],
                "rows": len(rows),
                "exact_duplicates": len(rows) - len({tuple(r) for r in rows}),
                "iso_dates": sum(bool(_ISO.match(v)) for v in values),
                "day_first_dates": sum(bool(_DMY.match(v)) for v in values),
                "comma_decimals": sum(bool(_COMMA_DECIMAL.match(v)) for v in values),
                "negative_values": sum(bool(_NEGATIVE.match(v)) for v in values),
            }
        )
    keys = ("rows", "exact_duplicates", "negative_values", "comma_decimals", "day_first_dates")
    return {
        "files": per_file,
        "totals": {k: sum(int(p[k]) for p in per_file) for k in keys},
        "encodings": sorted({p["encoding"] for p in per_file}),
        "headers": sorted({",".join(p["header"]) for p in per_file}),
    }


PROFILE_SYSTEM = (
    "You are a data profiling agent. You receive statistics computed from raw CSV exports. "
    'Answer with one JSON object: {"summary": str, "issues": [{"code": str, '
    '"severity": "info"|"warning"|"error", "detail": str}]}.'
)


def profile(ctx: StationContext, *, repairs: int = 0) -> Mapping[str, Any]:
    stats = profile_stats(ctx.inputs["ingest"]["exports"])
    compact = {"totals": stats["totals"], "encodings": stats["encodings"]}
    compact["headers"] = stats["headers"]
    findings = _ask(ctx, PROFILE_SYSTEM, f"Statistics: {_dumps(compact)}", ProfileFindings, repairs)
    return {"report": {"stats": stats, "findings": findings.model_dump(mode="json")}}


# ------------------------------------------------------------ propose_rules
RULES_SYSTEM = (
    "You are a data engineering agent. Propose a target schema and cleaning rules for "
    "consolidating branch sales exports. Allowed rule ops: map_columns, parse_dates, "
    "normalise_decimal_comma, drop_exact_duplicates, drop_negative_amounts, flag_refunds. "
    'Answer with one JSON object: {"target_schema": [...], "rules": [...], "rationale": str}.'
)

# Only a real model gets this sentence: the simulated script was written for RULES_SYSTEM, and
# the simulator's token counts (in the golden audit chains) are taken on the system message.
RULES_LIVE_SYSTEM = (
    f"{RULES_SYSTEM} Each map_columns target must be one of: {', '.join(CANONICAL_COLUMNS)}."
)


def propose_rules(ctx: StationContext, *, repairs: int = 0) -> Mapping[str, Any]:
    exports = ctx.inputs["ingest"]["exports"]
    samples = {
        f["branch"]: {"header": f["header"], "sample": f["rows"][:2]}
        for f in reversed(exports["files"])  # earliest day wins
    }
    report = ctx.inputs["profile"]["report"]  # approved by a validator at gate_profile
    profile_facts = {
        "totals": report["stats"]["totals"],
        "issues": [f"{i['code']}: {i['detail']}" for i in report["findings"]["issues"]],
    }
    prompt = compose_prompt(  # neutralises section markers in the data
        f"Approved profile: {_dumps(profile_facts)}\nBranch exports: {_dumps(samples)}",
        **_feedback_sections(ctx.feedback),
    )
    system = RULES_LIVE_SYSTEM if repairs else RULES_SYSTEM
    ruleset = _ask(ctx, system, prompt, RuleSet, repairs)
    return {
        "rules": {
            "ruleset": ruleset.model_dump(mode="json"),
            "attempt": ctx.attempt,
            "feedback_considered": list(ctx.feedback),
        }
    }


# ---------------------------------------------------------------- transform
def _approved_ruleset(inputs: Mapping[str, Any]) -> RuleSet:
    return RuleSet.model_validate(inputs["propose_rules"]["rules"]["ruleset"])


def _column_index(header: list[str], mapping: Mapping[str, str], file: str) -> dict[str, int]:
    folded = {k.strip().casefold(): v for k, v in mapping.items()}
    names = [h.strip().casefold() for h in header]
    if len(set(names)) != len(names):
        raise ValueError(f"{file}: duplicate column names in the header")
    index: dict[str, int] = {}
    for i, name in enumerate(names):
        target = folded.get(name)
        if target is None:
            continue
        if target in index:
            raise ValueError(f"{file}: two columns map to '{target}'")
        index[target] = i
    missing = [c for c in CANONICAL_COLUMNS if c not in index]
    if missing:
        raise ValueError(f"{file}: no source column mapped to {', '.join(missing)}")
    return index


def render_csv(columns: list[str], rows: list[list[Any]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n", quoting=csv.QUOTE_ALL)
    writer.writerow([safe_cell(c) for c in columns])
    writer.writerows([safe_cell(c) for c in row] for row in rows)
    return buffer.getvalue().encode("utf-8")


def transform(ctx: StationContext, *, root: Path) -> Mapping[str, Any]:
    """Apply exactly the approved rules, nothing more, and stage the clean CSV."""
    ruleset = _approved_ruleset(ctx.inputs)
    ops = {type(r) for r in ruleset.rules}
    mapping = next(r for r in ruleset.rules if isinstance(r, MapColumns)).mapping
    formats = [f for r in ruleset.rules if isinstance(r, ParseDates) for f in r.formats]
    if not formats:
        raise ValueError("the approved rules do not say how to parse dates")
    flag_refunds = FlagRefunds in ops
    columns = ["branch", *CANONICAL_COLUMNS] + (["is_refund"] if flag_refunds else [])
    dropped = {"exact_duplicates": 0, "negative_amounts": 0}
    out: list[list[Any]] = []
    for f in ctx.inputs["ingest"]["exports"]["files"]:
        idx = _column_index(f["header"], mapping, f["file"])
        seen: set[tuple[str, ...]] = set()
        for raw in f["rows"]:
            key = tuple(raw)
            if DropExactDuplicates in ops:
                if key in seen:
                    dropped["exact_duplicates"] += 1
                    continue
                seen.add(key)
            day = _parse_date(raw[idx["date"]].strip(), formats, f["file"])
            text = raw[idx["amount"]].strip()
            if NormaliseDecimalComma in ops:
                text = text.replace(",", ".")
            amount = parse_amount(text, f["file"])
            qty = parse_qty(raw[idx["qty"]], f["file"])
            if DropNegativeAmounts in ops and amount < 0:
                dropped["negative_amounts"] += 1
                continue
            row: list[Any] = [
                f["branch"], day, raw[idx["receipt_id"]].strip(), raw[idx["sku"]].strip(),
                raw[idx["product"]].strip(), qty, f"{amount:.2f}",
            ]  # fmt: skip
            if flag_refunds:
                row.append(amount < 0)
            out.append(row)
    out.sort(key=lambda r: (r[0], r[1], r[2]))
    # Everything is computed and validated before anything touches the disk.
    net_revenue = f"{sum((Decimal(r[6]) for r in out), Decimal('0')):.2f}"
    content = render_csv(columns, out)
    dataset = {
        "columns": columns,
        "rows": out,
        "row_count": len(out),
        "net_revenue": net_revenue,
        "dropped": dropped,
        "staged_file": {"name": CLEAN_FILE, "sha256": hashlib.sha256(content).hexdigest()},
    }
    write_files_atomically(workspace_folder(root, ctx, "staging_dir"), {CLEAN_FILE: content})
    return {"dataset": dataset}


def _parse_date(value: str, formats: Sequence[str], file: str) -> str:
    for fmt in formats:
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"{file}: date {value!r} matches none of the approved formats")


# ----------------------------------------------------------- generate_tests
TESTS_SYSTEM = (
    "You are a data quality agent. Write data tests for the consolidated dataset. Allowed "
    "kinds: revenue_reconciles, row_count_reconciles, no_exact_duplicates, dates_are_iso, "
    'refunds_preserved. Answer with one JSON object: {"tests": [...], "rationale": str}.'
)


def generate_tests(ctx: StationContext, *, repairs: int = 0) -> Mapping[str, Any]:
    ruleset = _approved_ruleset(ctx.inputs)
    dataset = ctx.inputs["transform"]["dataset"]
    facts = {
        "rules": [f"{r.id}:{r.op}" for r in ruleset.rules],
        "columns": dataset["columns"],
        "row_count": dataset["row_count"],
    }
    suite = _ask(ctx, TESTS_SYSTEM, f"Dataset facts: {_dumps(facts)}", TestSuite, repairs)
    return {"suite": suite.model_dump(mode="json")}


# ------------------------------------------------------------------ inspect
INSPECT_SYSTEM = (
    "You are an independent inspector. You did not produce this data. Comment on the check "
    'results you receive. Answer with one JSON object: {"comment": str}.'
)


def _lenient_amount(text: str) -> Decimal:
    """The inspector's own reading of an amount, independent of the approved rules."""
    value = text.strip()
    if "," in value and "." not in value:
        value = value.replace(",", ".")
    return parse_amount(value, "raw export")


def expected_totals(exports: Mapping[str, Any], mapping: Mapping[str, str]) -> dict[str, Any]:
    """Recompute from the raw exports: unique rows, refunds included."""
    rows = 0
    negatives = 0
    revenue = Decimal("0")
    for f in exports["files"]:
        idx = _column_index(f["header"], mapping, f["file"])
        for raw in dict.fromkeys(tuple(r) for r in f["rows"]):
            amount = _lenient_amount(raw[idx["amount"]])
            rows += 1
            negatives += amount < 0
            revenue += amount
    return {"rows": rows, "refund_rows": negatives, "net_revenue": f"{revenue:.2f}"}


def inspect(ctx: StationContext, *, repairs: int = 0) -> Mapping[str, Any]:
    ruleset = _approved_ruleset(ctx.inputs)
    mapping = next(r for r in ruleset.rules if isinstance(r, MapColumns)).mapping
    dataset = ctx.inputs["transform"]["dataset"]
    suite = TestSuite.model_validate(ctx.inputs["generate_tests"]["suite"])
    expected = expected_totals(ctx.inputs["ingest"]["exports"], mapping)
    rows: list[list[Any]] = dataset["rows"]
    amount_at = dataset["columns"].index("amount")
    clean_refunds = sum(Decimal(r[amount_at]) < 0 for r in rows)

    def check(cid: str, kind: str, passed: bool, detail: str) -> dict[str, Any]:
        return {"id": cid, "kind": kind, "passed": passed, "detail": detail}

    revenue_ok = dataset["net_revenue"] == expected["net_revenue"]
    revenue_detail = (
        f"clean net revenue {dataset['net_revenue']} vs {expected['net_revenue']} "
        "recomputed from the raw exports"
    )
    checks = [check("I1", "independent_revenue", revenue_ok, revenue_detail)]
    for test in suite.tests:
        if test.kind == "revenue_reconciles":
            checks.append(check(test.id, test.kind, revenue_ok, revenue_detail))
        elif test.kind == "row_count_reconciles":
            ok = dataset["row_count"] == expected["rows"]
            detail = f"{dataset['row_count']} clean rows vs {expected['rows']} unique raw rows"
            checks.append(check(test.id, test.kind, ok, detail))
        elif test.kind == "no_exact_duplicates":
            dupes = len(rows) - len({_dumps(r) for r in rows})
            checks.append(check(test.id, test.kind, dupes == 0, f"{dupes} duplicate rows"))
        elif test.kind == "dates_are_iso":
            bad = sum(not _ISO.match(str(r[1])) for r in rows)
            checks.append(check(test.id, test.kind, bad == 0, f"{bad} non-ISO dates"))
        else:  # refunds_preserved
            ok = clean_refunds == expected["refund_rows"]
            detail = (
                f"{clean_refunds} refund rows kept of {expected['refund_rows']} in the raw data"
            )
            checks.append(check(test.id, test.kind, ok, detail))
    verdict = "pass" if all(c["passed"] for c in checks) else "fail"
    results = [{k: c[k] for k in ("id", "passed", "detail")} for c in checks]
    note = _ask(ctx, INSPECT_SYSTEM, f"Check results: {_dumps(results)}", InspectorNote, repairs)
    return {
        "verdict": {
            "verdict": verdict,  # computed from the checks; the model cannot override it
            "checks": checks,
            "expected": expected,
            "clean": {"rows": dataset["row_count"], "net_revenue": dataset["net_revenue"]},
            "comment": note.comment,
        }
    }


# ---------------------------------------------------------------- reconcile
def parse_known_amount(text: str, decimal: str, file: str) -> Decimal:
    """Read an amount with the one decimal separator the branch's known schema uses.

    Documented rule for ambiguous numbers: the other separator is never accepted, so
    `1,234` is refused in a dot-decimal export (thousands separator or decimal comma?) and
    in a comma-decimal export (three decimals). Refuse rather than guess.
    """
    value = text.strip()
    other = "," if decimal == "." else "."
    if other in value:
        raise ValueError(f"{file}: amount {value[:40]!r} uses {other!r}, not the known {decimal!r}")
    return parse_amount(value.replace(",", "."), file)


def known_source_rows(exports: Mapping[str, Any]) -> tuple[list[tuple[Any, ...]], list[str]]:
    """Canonical rows recomputed from the raw exports with the pack's fixed export schemas.

    Uses nothing an agent proposed: header, delimiter, date format and decimal separator per
    branch come from `KNOWN_EXPORTS`. Exact duplicate rows within a file are export glitches.
    """
    rows: list[tuple[Any, ...]] = []
    problems: list[str] = []
    for f in exports["files"]:
        schema = KNOWN_EXPORTS.get(f["branch"])
        if schema is None:
            problems.append(f"{f['file']}: branch {f['branch']!r} has no known export schema")
            continue
        if list(f["header"]) != list(schema.header) or f["delimiter"] != schema.delimiter:
            problems.append(f"{f['file']}: header or delimiter differs from the known schema")
            continue
        for raw in dict.fromkeys(tuple(r) for r in f["rows"]):
            if len(raw) != len(schema.header):
                problems.append(f"{f['file']}: a row has {len(raw)} fields")
                continue
            try:
                day = datetime.strptime(raw[0].strip(), schema.date_format).date().isoformat()
                qty = parse_qty(raw[4], f["file"])
                amount = parse_known_amount(raw[5], schema.decimal, f["file"])
            except ValueError as exc:
                problems.append(str(exc))
                continue
            receipt, sku, product = (raw[i].strip() for i in (1, 2, 3))
            rows.append((f["branch"], day, receipt, sku, product, qty, f"{amount:.2f}"))
    return rows, problems


def reconcile(ctx: StationContext) -> Mapping[str, Any]:
    """Deterministic control: the clean dataset must match the raw exports, column by column.

    A tool, not an agent, and independent of the approved rules: it reads the raw exports
    with the pack's own known schemas (`KNOWN_EXPORTS`) and compares row count, net revenue,
    quantity sum, SKU and receipt multisets and the full rows with the transform output.
    `catalogue` refuses to publish on any mismatch, whatever the validators approved. It
    checks against the schemas this pack knows; an export it does not know fails it.
    """
    dataset = ctx.inputs["transform"]["dataset"]
    source, problems = known_source_rows(ctx.inputs["ingest"]["exports"])
    clean = [(*r[:5], int(r[5]), str(r[6])) for r in dataset["rows"]]

    def revenue(rows: list[tuple[Any, ...]]) -> str:
        return f"{sum((Decimal(r[6]) for r in rows), Decimal('0')):.2f}"

    expected = {
        "rows": len(source),
        "net_revenue": revenue(source),
        "qty_sum": sum(int(r[5]) for r in source),
    }
    got = {
        "rows": len(clean),
        "net_revenue": revenue(clean),
        "qty_sum": sum(int(r[5]) for r in clean),
    }
    mismatches = problems[:10]
    if got["net_revenue"] != expected["net_revenue"]:
        mismatches.append(
            f"net revenue {got['net_revenue']} != {expected['net_revenue']} from the sources"
        )
    if got["rows"] != expected["rows"]:
        mismatches.append(f"{got['rows']} rows != {expected['rows']} unique source rows")
    if got["qty_sum"] != expected["qty_sum"]:
        mismatches.append(f"quantity sum {got['qty_sum']} != {expected['qty_sum']}")
    for column, at in (("sku", 3), ("receipt_id", 2)):
        if Counter(r[at] for r in clean) != Counter(r[at] for r in source):
            mismatches.append(f"{column} values differ from the sources")
    extra = sum((Counter(clean) - Counter(source)).values())
    missing = sum((Counter(source) - Counter(clean)).values())
    if extra or missing:
        mismatches.append(f"rows differ: {extra} not in the sources, {missing} source rows missing")
    return {
        "result": {
            "ok": not mismatches,
            "mismatches": mismatches,
            "expected": expected,
            "clean": got,
        }
    }


# ---------------------------------------------------------------- catalogue
def catalogue(ctx: StationContext, *, root: Path) -> Mapping[str, Any]:
    """Publish the approved dataset with its documentation and lineage.

    It runs only after a human approved publication at gate_publish. It reads only tool
    output and human-approved artifacts, and it refuses to publish when the deterministic
    reconciliation failed, whatever the humans approved.
    """
    check = ctx.inputs["reconcile"]["result"]
    if check["ok"] is not True:
        raise ValueError("refusing to publish: " + "; ".join(check["mismatches"]))
    dataset = ctx.inputs["transform"]["dataset"]
    content = render_csv(dataset["columns"], dataset["rows"])
    sha = hashlib.sha256(content).hexdigest()
    if sha != dataset["staged_file"]["sha256"]:
        raise ValueError("the dataset differs from the one staged by transform")
    ruleset = _approved_ruleset(ctx.inputs)
    entry = {
        "dataset": "retail_sales_consolidated",
        "file": CLEAN_FILE,
        "sha256": sha,
        "columns": dataset["columns"],
        "row_count": dataset["row_count"],
        "net_revenue": dataset["net_revenue"],
        "lineage": {
            "sources": [
                {"file": f["file"], "sha256": f["sha256"], "encoding": f["encoding"]}
                for f in ctx.inputs["ingest"]["exports"]["files"]
            ],
            "rules": [f"{r.id}:{r.op}" for r in ruleset.rules],
            "dropped": dataset["dropped"],
        },
    }
    document = (json.dumps(entry, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    write_files_atomically(
        workspace_folder(root, ctx, "publish_dir"),
        {CLEAN_FILE: content, "catalogue.json": document},
    )
    return {"entry": entry}


# Each AI station's live system message and answer model, for the live budget's worst case.
AGENT_SYSTEMS: dict[str, tuple[str, type[BaseModel]]] = {
    "profile": (PROFILE_SYSTEM, ProfileFindings),
    "propose_rules": (RULES_LIVE_SYSTEM, RuleSet),
    "generate_tests": (TESTS_SYSTEM, TestSuite),
    "inspect": (INSPECT_SYSTEM, InspectorNote),
}


def make_handlers(root: Path, *, json_repairs: int = 0) -> dict[str, Handler]:
    """Handlers bound to one workspace root (tools resolve their folders inside it).

    `json_repairs`: how many times an agent may ask a real model to fix an invalid JSON answer
    (each repair is an extra, budget-checked, audited model call). 0 for the simulator, whose
    scripts are deterministic; with repairs the agents also send the JSON Schema of the answer.
    """

    def bind(fn: Callable[..., Mapping[str, Any]]) -> Handler:
        return lambda ctx: fn(ctx, root=root)

    def agent(fn: Callable[..., Mapping[str, Any]]) -> Handler:
        if not json_repairs:
            return fn
        return lambda ctx: fn(ctx, repairs=json_repairs)

    return {
        "data.ingest": bind(ingest),
        "data.profile": agent(profile),
        "data.propose_rules": agent(propose_rules),
        "data.transform": bind(transform),
        "data.reconcile": reconcile,
        "data.generate_tests": agent(generate_tests),
        "data.inspect": agent(inspect),
        "data.catalogue": bind(catalogue),
    }
