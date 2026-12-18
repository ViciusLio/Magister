"""Seeded generator of messy, synthetic daily sales exports from three shop branches.

Stdlib only and fully deterministic for a given seed. The data is invented: products and
receipt numbers only, no customers and no personal data of any kind.

Defects planted on purpose, as real exports have them:
- encodings differ (UTF-8 and Latin-1), as do delimiters and column names;
- dates are ISO (`2026-11-02`) or day-first (`02/11/2026`);
- decimals use a dot or a comma;
- export glitches repeat some rows exactly;
- refunds are negative quantities and amounts. They are legitimate and must be kept.
"""

from __future__ import annotations

import csv
import io
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path


@dataclass(frozen=True)
class Branch:
    name: str
    encoding: str
    delimiter: str
    header: tuple[str, str, str, str, str, str]
    date_format: str
    decimal: str


BRANCHES: tuple[Branch, ...] = (
    Branch(
        "milano", "utf-8", ",", ("date", "receipt_id", "sku", "product", "qty", "amount"),
        "%Y-%m-%d", ".",
    ),
    Branch(
        "torino", "latin-1", ";",
        ("data", "scontrino", "codice", "prodotto", "quantita", "importo"),
        "%d/%m/%Y", ",",
    ),
    Branch(
        "napoli", "utf-8", ",", ("Date", "Receipt", "SKU", "Product", "Qty", "Amount"),
        "%d/%m/%Y", ".",
    ),
)  # fmt: skip

# The export schemas this pack knows. `reconcile` reads raw exports with these, never with
# the rules an agent proposed.
KNOWN_EXPORTS: dict[str, Branch] = {b.name: b for b in BRANCHES}

PRODUCTS: tuple[tuple[str, str, Decimal], ...] = (
    ("CAF-01", "Caffè espresso", Decimal("1.20")),
    ("CAP-02", "Cappuccino", Decimal("1.60")),
    ("COR-03", "Cornetto", Decimal("1.30")),
    ("PAN-04", "Panettone 1kg", Decimal("24.90")),
    ("GIA-05", "Gianduiotti 250g", Decimal("8.50")),
    ("SFO-06", "Sfogliatella", Decimal("2.20")),
    ("BAB-07", "Babà al rum", Decimal("3.00")),
    ("GRI-08", "Grissini torinesi", Decimal("3.40")),
)

FIRST_DAY = date(2026, 11, 2)
DAYS = 3


@dataclass(frozen=True)
class GeneratedFile:
    path: Path
    branch: str
    encoding: str
    rows: int  # data rows written, duplicates included
    duplicates: int
    refunds: int


@dataclass
class GroundTruth:
    """What a correct consolidation must produce. Used by tests and the report, never by agents."""

    unique_rows: int = 0
    duplicates: int = 0
    refunds: int = 0
    refund_total: Decimal = Decimal("0")
    net_revenue: Decimal = Decimal("0")
    files: list[GeneratedFile] = field(default_factory=list)


def _rows_for(
    rng: random.Random, branch: Branch, day: date, *, force_refund: bool
) -> list[tuple[date, str, str, str, int, Decimal]]:
    stamp = day.strftime("%Y%m%d")
    count = rng.randint(8, 12)
    refund_at = rng.randrange(1, count) if force_refund else -1
    rows: list[tuple[date, str, str, str, int, Decimal]] = []
    for i in range(count):
        sku, name, price = PRODUCTS[0] if i == 0 else rng.choice(PRODUCTS)  # always one "è"
        qty = rng.randint(1, 4)
        receipt = f"{branch.name[:2].upper()}-{stamp}-{i + 1:04d}"
        if i == refund_at or (i > 0 and rng.random() < 0.08):
            qty, receipt = -qty, receipt + "R"
        rows.append((day, receipt, sku, name, qty, price * qty))
    return rows


def _render(branch: Branch, rows: list[tuple[date, str, str, str, int, Decimal]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=branch.delimiter, lineterminator="\r\n")
    writer.writerow(branch.header)
    for day, receipt, sku, name, qty, amount in rows:
        text = f"{amount:.2f}"
        if branch.decimal == ",":
            text = text.replace(".", ",")
        writer.writerow([day.strftime(branch.date_format), receipt, sku, name, qty, text])
    return buffer.getvalue().encode(branch.encoding)


def generate(out_dir: Path, *, seed: int = 7) -> GroundTruth:
    """Write one CSV per branch and day into `out_dir` and return the ground truth."""
    rng = random.Random(seed)  # noqa: S311  (synthetic demo data, not security)
    out_dir.mkdir(parents=True, exist_ok=True)
    truth = GroundTruth()
    for b_index, branch in enumerate(BRANCHES):
        for d in range(DAYS):
            day = FIRST_DAY + timedelta(days=d)
            unique = _rows_for(rng, branch, day, force_refund=d == b_index)
            rows = list(unique)
            duplicates = 0
            if d == 0 or rng.random() < 0.5:  # every branch has at least one duplicate
                pick = rng.randrange(len(unique))
                rows.insert(pick + 1, unique[pick])
                duplicates = 1
            path = out_dir / f"{branch.name}_{day.isoformat()}.csv"
            path.write_bytes(_render(branch, rows))
            refunds = [r for r in unique if r[5] < 0]
            truth.unique_rows += len(unique)
            truth.duplicates += duplicates
            truth.refunds += len(refunds)
            truth.refund_total += sum((r[5] for r in refunds), Decimal("0"))
            truth.net_revenue += sum((r[5] for r in unique), Decimal("0"))
            truth.files.append(
                GeneratedFile(
                    path=path,
                    branch=branch.name,
                    encoding=branch.encoding,
                    rows=len(rows),
                    duplicates=duplicates,
                    refunds=len(refunds),
                )
            )
    return truth
