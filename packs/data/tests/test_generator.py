from __future__ import annotations

import csv
import io
from pathlib import Path

from magister_data.generator import BRANCHES, PRODUCTS, generate


def _texts(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(folder.glob("*.csv"))}


def test_same_seed_same_bytes_other_seed_other_data(tmp_path: Path) -> None:
    a = generate(tmp_path / "a", seed=11)
    b = generate(tmp_path / "b", seed=11)
    c = generate(tmp_path / "c", seed=12)
    assert _texts(tmp_path / "a") == _texts(tmp_path / "b")
    assert _texts(tmp_path / "a") != _texts(tmp_path / "c")
    assert a.net_revenue == b.net_revenue
    assert len(_texts(tmp_path / "a")) == 9 == len(a.files)
    assert {f.branch for f in c.files} == {"milano", "torino", "napoli"}


def test_planted_defects_are_present(tmp_path: Path) -> None:
    truth = generate(tmp_path, seed=7)
    torino = (tmp_path / "torino_2026-11-02.csv").read_bytes()
    milano = (tmp_path / "milano_2026-11-02.csv").read_bytes()
    napoli = (tmp_path / "napoli_2026-11-02.csv").read_bytes()

    # encodings: Latin-1 is not valid UTF-8; the accented product survives either way
    try:
        torino.decode("utf-8")
        raise AssertionError("torino export should not be valid UTF-8")
    except UnicodeDecodeError:
        pass
    assert "Caffè" in torino.decode("latin-1") and "Caffè" in milano.decode("utf-8")

    t_rows = list(csv.reader(io.StringIO(torino.decode("latin-1")), delimiter=";"))
    m_rows = list(csv.reader(io.StringIO(milano.decode("utf-8"))))
    n_rows = list(csv.reader(io.StringIO(napoli.decode("utf-8"))))
    assert t_rows[0] != m_rows[0] != n_rows[0]  # different column names
    assert m_rows[1][0] == "2026-11-02"  # ISO dates
    assert t_rows[1][0] == "02/11/2026" and n_rows[1][0] == "02/11/2026"  # day-first
    assert all("," in r[5] for r in t_rows[1:])  # decimal comma
    assert all("." in r[5] for r in m_rows[1:])  # decimal dot

    # exact duplicates on every branch, refunds (negative amounts) present and counted
    for branch in BRANCHES:
        files = [f for f in truth.files if f.branch == branch.name]
        assert sum(f.duplicates for f in files) >= 1
        assert sum(f.refunds for f in files) >= 1
    assert len(m_rows) - 1 > len({tuple(r) for r in m_rows[1:]})
    assert truth.refunds >= 3 and truth.refund_total < 0 < truth.net_revenue


def test_generated_files_hold_only_synthetic_vocabulary(tmp_path: Path) -> None:
    import re

    generate(tmp_path, seed=3)
    names = {name for _, name, _ in PRODUCTS}
    skus = {sku for sku, _, _ in PRODUCTS}
    headers = {h for b in BRANCHES for h in b.header}
    patterns = [
        re.compile(r"^\d{4}-\d{2}-\d{2}$"),  # ISO date
        re.compile(r"^\d{2}/\d{2}/\d{4}$"),  # day-first date
        re.compile(r"^[A-Z]{2}-\d{8}-\d{4}R?$"),  # synthetic receipt number
        re.compile(r"^-?\d{1,2}$"),  # quantity
        re.compile(r"^-?\d{1,4}[.,]\d{2}$"),  # amount
    ]
    cells = 0
    for path in tmp_path.glob("*.csv"):
        branch = next(b for b in BRANCHES if path.name.startswith(b.name))
        text = path.read_bytes().decode(branch.encoding)
        assert "@" not in text and not re.search(r"\d{9,}", text)  # no emails, phone numbers
        for row in csv.reader(io.StringIO(text), delimiter=branch.delimiter):
            for cell in row:
                cells += 1
                known = cell in names or cell in skus or cell in headers
                assert known or any(p.match(cell) for p in patterns), cell
    assert cells > 500
