"""The visual page follows the same rules as the Control Room page: no HTML sinks, no inline
script or style, no external assets, every string in both languages, read-only requests.
A real-browser check runs when Playwright and Chromium are installed."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from magister.server.app import STATIC

from .test_frontend import SINKS

JS = [STATIC / "visual.js", STATIC / "visual-i18n.js"]


@pytest.mark.parametrize("path", JS, ids=lambda p: p.name)
def test_visual_scripts_use_no_html_sinks(path: Path) -> None:
    code = path.read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
    code = re.sub(r"^\s*//.*$", "", code, flags=re.M)
    assert not SINKS.findall(code)


def test_visual_page_has_no_inline_script_style_or_external_assets() -> None:
    html = (STATIC / "visual.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert not re.search(r"<style|\sstyle=|\son[a-z]+=", html, flags=re.I)
    assert not re.search(r"(src|href)=\"(https?:)?//", html)
    for asset in re.findall(r"(?:src|href)=\"(/static/[^\"]+)\"", html):
        assert (STATIC / asset.removeprefix("/static/")).is_file()


def test_visual_css_loads_nothing_external() -> None:
    css = (STATIC / "visual.css").read_text(encoding="utf-8")
    assert "@import" not in css and "url(" not in css


def test_visual_script_only_reads() -> None:
    """Sign-in (POST /session) is the only write; no run, gate or Andon action exists here."""
    code = (STATIC / "visual.js").read_text(encoding="utf-8")
    calls = re.findall(r"api\(\"([A-Z]+)\",\s*\"([^\"]+)\"", code)
    assert calls
    for method, path in calls:
        assert method == "GET" or (method == "POST" and path == "/session"), (method, path)
    assert "/andon" not in code and "/decision" not in code


def test_visual_links_are_allow_listed() -> None:
    code = (STATIC / "visual.js").read_text(encoding="utf-8")
    assert 'throw new Error("refused link")' in code
    assert "javascript:" not in code


def _keys(lang: str) -> set[str]:
    text = (STATIC / "visual-i18n.js").read_text(encoding="utf-8")
    start = text.index(f"  {lang}: {{")
    end = text.index("\n  },", start)
    return set(re.findall(r"^\s{4}([a-z0-9_]+):", text[start:end], flags=re.M))


def test_both_languages_have_every_key_the_visual_page_uses() -> None:
    en, it = _keys("en"), _keys("it")
    assert en and en == it
    code = (STATIC / "visual.js").read_text(encoding="utf-8")
    used = set(re.findall(r"\bt\(\"([a-z0-9_]+)\"\)", code))
    used |= set(re.findall(r"\btf\(\"([a-z0-9_]+)\",", code))  # tf("step_" + ...) is dynamic
    html = (STATIC / "visual.html").read_text(encoding="utf-8")
    used |= set(re.findall(r"data-i18n(?:-label|-title)?=\"([a-z0-9_]+)\"", html))
    assert used <= en, sorted(used - en)
    dynamic = [
        *(f"st_{s}" for s in ("running", "awaiting_gate", "stopped", "completed", "rejected",
                              "failed", "interrupted", "unreadable")),
        *(f"s_{s}" for s in ("pending", "running", "done", "waiting", "approved", "rejected",
                             "failed", "stopped")),
        *(f"k_{k}" for k in ("agent", "tool", "inspector", "gate")),
        *(f"se_{e}" for e in ("read", "write", "external")),
        *(f"d_{d}" for d in ("approve", "reject", "edit", "waiting")),
        *(f"step_{d}" for d in ("ok", "failed", "approve", "reject", "edit")),
        *(f"role_{r}" for r in ("architect", "validator", "manager")),
        *(f"stopper_{k}" for k in ("gate", "check", "agent", "andon", "integrity", "other")),
        "kind_agent", "kind_system",
    ]  # fmt: skip
    assert set(dynamic) <= en, sorted(set(dynamic) - en)
    filters = set(re.findall(r"\"(f_[a-z_]+)\"", code))
    assert filters and filters <= en


def test_both_languages_fill_the_same_placeholders() -> None:
    text = (STATIC / "visual-i18n.js").read_text(encoding="utf-8")

    def table(lang: str) -> dict[str, str]:
        start = text.index(f"  {lang}: {{")
        end = text.index("\n  },", start)
        return dict(
            re.findall(r"^\s{4}([a-z0-9_]+): \"((?:[^\"\\]|\\.)*)\"", text[start:end], re.M)
        )

    en, it = table("en"), table("it")
    for key, value in en.items():
        assert set(re.findall(r"\{[a-z_]+\}", value)) == set(re.findall(r"\{[a-z_]+\}", it[key])), (
            key
        )


def test_main_page_links_to_the_visual_page() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'href="/visual#/overview"' in html
