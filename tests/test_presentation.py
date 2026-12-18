"""The presentation pages: EN and IT twins have the same slides, and nothing loads from outside."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "check_presentation.py"
PAGES = ROOT / "docs" / "presentation"


def _checker() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_presentation", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _deck(slides: int, extra: str = "") -> str:
    body = "".join(f"<section><p>{i}</p></section>" for i in range(slides))
    head = "<head><style>a { color: red; }</style></head>"
    return f"<!DOCTYPE html><html>{head}<body>{body}{extra}</body></html>"


def _write_all(folder: Path, en: int, it: int, extra: str = "") -> None:
    # Every pair the checker requires, so a new deck in PAIRS needs no change here.
    for en_name, it_name in _checker().PAIRS:
        (folder / en_name).write_text(_deck(en, extra), encoding="utf-8")
        (folder / it_name).write_text(_deck(it), encoding="utf-8")


def test_published_pages_pass() -> None:
    assert _checker().check(PAGES) == []


def test_slide_counts_must_match(tmp_path: Path) -> None:
    _write_all(tmp_path, 3, 2)
    problems = _checker().check(tmp_path)
    assert any("has 3 slides but" in p for p in problems)


def test_external_resources_are_refused(tmp_path: Path) -> None:
    loaders = [
        '<script src="https://cdn.example.com/x.js"></script>',
        '<img src="//example.com/a.png" alt="">',
        '<link rel="stylesheet" href="site.css">',
        '<div style="background: url(https://example.com/b.png)"></div>',
        "<style>@import 'https://example.com/c.css';</style>",
        '<iframe title="x"></iframe>',
    ]
    for html in loaders:
        _write_all(tmp_path, 2, 2, html)
        assert _checker().check(tmp_path), html


def test_links_and_inline_images_are_allowed(tmp_path: Path) -> None:
    ok = (
        '<a href="https://github.com/ViciusLio/Magister">code</a>'
        '<img src="data:image/jpeg;base64,AAAA" alt="">'
    )
    _write_all(tmp_path, 2, 2, ok)
    assert _checker().check(tmp_path) == []
