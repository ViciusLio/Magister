"""The visual page follows the same rules as the Control Room page: no HTML sinks, no inline
script or style, no external assets, every string in both languages, read-only requests.
A real-browser check runs when Playwright and Chromium are installed."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from magister.server.app import STATIC

from .conftest import HOSTILE, TOKENS, toy_lines
from .test_frontend import SINKS, _browser, _serve

JS = [STATIC / "visual.js", STATIC / "visual-i18n.js", STATIC / "demo-banner.js"]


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


@pytest.mark.parametrize("name", ["visual.css", "demo-banner.css"])
def test_visual_css_loads_nothing_external(name: str) -> None:
    css = (STATIC / name).read_text(encoding="utf-8")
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
    # External links: the project's own docs only, never a URL from the server.
    assert "https://github.com/ViciusLio/Magister/blob/main/docs/" in code
    urls = set(re.findall(r"https?://[A-Za-z0-9.:/-]*", code))
    assert urls == {
        "https://github.com/ViciusLio/Magister/blob/main/docs/",
        "http://www.w3.org/2000/svg",  # the SVG namespace, not a link
        "http://localhost:",  # the demo people's sign-in address, shown as text
    }, urls


def test_demo_banner_script_only_reads_the_public_flag() -> None:
    code = (STATIC / "demo-banner.js").read_text(encoding="utf-8")
    assert re.findall(r"fetch\(\"([^\"]+)\"", code) == ["/api/v1/visual/demo"]
    assert "method" not in code and "token" not in code.lower()


def test_every_concept_has_text_and_a_doc_in_both_languages() -> None:
    code = (STATIC / "visual.js").read_text(encoding="utf-8")
    block = code[code.index("const CONCEPT_DOCS = {") :]
    block = block[: block.index("};")]
    concepts = re.findall(r"([a-z_]+): \"([a-z-]+\.md(?:#[a-z0-9-]+)?)\"", block)
    assert len(concepts) >= 10
    docs = Path(__file__).resolve().parents[2] / "docs"
    en, it = _keys("en"), _keys("it")
    for key, target in concepts:
        assert {f"c_{key}", f"c_{key}_t"} <= en & it, key
        page, _, anchor = target.partition("#")
        text = (docs / page).read_text(encoding="utf-8")
        if anchor:
            headings = [
                re.sub(r"[^a-z0-9 -]", "", h.strip().lower()).replace(" ", "-")
                for h in re.findall(r"^#+ (.+)$", text, flags=re.M)
            ]
            assert anchor in headings, (key, target)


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
        *(f"ck_{k}" for k in ("now", "next", "tip", "why", "warn", "pack")),
        *(f"perm_{p}" for p in ("decide_gate", "pull_andon", "release_andon", "start_live_run",
                                "edit_line")),
        *(f"c_{c}" for c in ("gate", "agent", "tool", "inspector", "side_effect", "sod",
                             "andon", "budget", "audit", "provenance", "rework", "roles",
                             "personas")),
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


def test_main_page_links_to_the_guided_demo_and_loads_the_demo_banner() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'href="/visual#/guide"' in html
    assert '<script src="/static/demo-banner.js" defer></script>' in html


# --------------------------------------------------------------- real browser
def _wait_for_gate(base: str, rid: str, headers: dict[str, str]) -> dict[str, Any]:
    """The run reaches its gate in a worker thread: wait for it instead of racing it."""
    import time

    import httpx

    deadline = time.monotonic() + 10
    while True:
        res = httpx.get(f"{base}/api/v1/runs/{rid}/gate", headers=headers)
        if res.status_code == 200 or time.monotonic() > deadline:
            assert res.status_code == 200, res.text
            gate: dict[str, Any] = res.json()
            return gate
        time.sleep(0.1)


@pytest.fixture
def visual_server(tmp_path: Path) -> Iterator[str]:
    yield from _serve(tmp_path, toy_lines())


def test_visual_views_render_hostile_text_as_text_in_a_real_browser(visual_server: str) -> None:
    import httpx

    auth = {"Authorization": f"Bearer {TOKENS['marco']}"}
    vera = {"Authorization": f"Bearer {TOKENS['vera']}"}
    rids = []
    for decision in ("reject", "approve"):
        rid = httpx.post(f"{visual_server}/api/v1/runs", json={"line": "hostile"}, headers=auth)
        rid = rid.json()["id"]
        gate = _wait_for_gate(visual_server, rid, auth)
        seen = {a["id"]: a["content_sha256"] for a in gate["artifacts"]}
        res = httpx.post(
            f"{visual_server}/api/v1/runs/{rid}/gates/{gate['request_id']}/decision",
            json={"decision": decision, "note": HOSTILE, "seen_sha256": seen},
            headers=vera,
        )
        assert res.status_code == 200
        rids.append(rid)
    pw, browser = _browser()
    try:
        page = browser.new_page(viewport={"width": 380, "height": 800})
        dialogs: list[str] = []

        def on_dialog(dialog: Any) -> None:
            dialogs.append(dialog.message)
            dialog.dismiss()

        page.on("dialog", on_dialog)
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(visual_server + "/visual")
        page.fill("#token", TOKENS["hugo"])
        page.click("button[type=submit]")
        page.wait_for_selector(".view-guide")
        page.click(".scenario-pick >> nth=1")  # reject and rework
        page.wait_for_selector(".scenario-box .checklist")
        page.goto(f"{visual_server}/visual#/story/{rids[0]}")
        page.wait_for_selector(".flow")
        page.wait_for_selector(".gate-history")
        page.wait_for_selector(".coach .scenario")
        assert page.locator(".coach li.coach-now").count() >= 1
        page.click(".coach details.concept >> nth=0")
        assert page.locator(".coach details.concept[open] .concept-pop").is_visible()
        assert HOSTILE in page.inner_text("main")
        assert page.locator("main img, main script").count() == 0
        assert page.locator("[aria-current=step]").count() == 1
        width = page.evaluate("document.documentElement.scrollWidth")
        assert width <= 380, f"horizontal overflow at 380px: {width}"
        page.keyboard.press("p")
        page.wait_for_selector("body.presenter")
        page.keyboard.press("Escape")
        page.wait_for_selector("body:not(.presenter)")
        for route, selector in (
            (f"audit/{rids[0]}", ".chain"),
            (f"costs/{rids[0]}", ".chart"),
            (f"compare/{rids[0]}/{rids[1]}", ".lanes"),
            ("overview", ".tiles"),
        ):
            page.goto(f"{visual_server}/visual#/{route}")
            page.wait_for_selector(selector)
            assert page.locator("main img, main script").count() == 0, route
        assert dialogs == [] and errors == []
    finally:
        browser.close()
        pw.stop()
