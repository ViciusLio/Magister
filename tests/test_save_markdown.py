"""The fixed Markdown renderer `md/1` (ADR 0031, decision 4), checked with an independent
CommonMark parser: the file holds exactly the headings, paragraphs and lists the layout
prescribes, no other node, and the same text after the documented replacements."""

from __future__ import annotations

import random
import re
from typing import Any

import pytest

from magister.save_spec import AI_SENTENCE, UnsupportedShape, file_name, render_markdown

HOSTILE = [
    "# heading", "Title\n===", "Title\n---", "---", "***", "* * *", "- item", "+ item", "1. one",
    "1) one", "> quote", "    code", "\tcode", "```\ncode\n```", "~~~\nx\n~~~", "`code`", "*a* _b_",
    "**a** __b__", "[text](http://evil.example)", "![img](http://evil.example/x.png)",
    "[ref]: http://evil.example", "[ref]", "[^1]: note", "<b>bold</b>", "<script>alert(1)</script>",
    "<!-- hidden -->", "<http://evil.example>", "&lt;b&gt; &amp; &#60;", "a\\\nb", "a  \nb", "\\",
    "| a | b |\n|---|---|\n| 1 | 2 |", "- [ ] task", "~~gone~~", "$x$", "line\n\n\nafter\n  \nlast",
    "\u202e: http://evil.example", "pay 100\u202e001 EUR\u202c", "zero\u200bwidth\ufeff",
    "\u2028x\u2029y",
    "a\rb", "a\r\nb", "nul\x00 esc\x1b[2J \x85 \x7f", "tag\U000e0041\U000e007f", "soft\u00adhyphen",
    "\u3164filler", "vs\ufe0f", "https://example.org/a_b", "", " ", "\n\n", "\u00a0lead",
    "\\[x](y)",
    "a\n# b", "a\n> b", "a\n- b", "a\n1. b", "a\n<div>\nb", "{#id}", "\\`", "\u2060j\u2064",
]  # fmt: skip


def _show(match: re.Match[str]) -> str:
    return f"[U+{ord(match.group()):04X}]"


# Written again here from the ADR, not imported: the test must not trust the renderer's table.
_VISIBLE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f"
    "\u200b-\u200f\u2028-\u202e\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufffb"
    "\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
)


def expected_text(text: str) -> list[str]:
    """The paragraphs a reader must find: visible replacements, lines trimmed, blank lines
    between paragraphs."""
    text = _VISIBLE.sub(_show, text.replace("\r\n", "\n"))
    lines = [line.strip(" \t") for line in text.split("\n")]
    paragraphs = [p.strip("\n") for p in re.split(r"\n{2,}", "\n".join(lines))]
    return [p for p in paragraphs if p] or ["(empty)"]


def parse(data: bytes) -> list[Any]:
    """A small tree from the independent parser: [(kind, text or children)]."""
    markdown_it = pytest.importorskip("markdown_it")
    tokens = markdown_it.MarkdownIt("commonmark").parse(data.decode("utf-8"))
    out: list[Any] = []
    stack: list[list[Any]] = [out]
    for tok in tokens:
        if tok.type == "inline":
            text = ""
            for child in tok.children:
                assert child.type in ("text", "text_special", "softbreak", "hardbreak"), child.type
                text += "\n" if child.type.endswith("break") else child.content
            stack[-1].append(text)
        elif tok.nesting == 1:
            node: list[Any] = [
                tok.type.removesuffix("_open") + (tok.tag if "head" in tok.type else "")
            ]
            stack[-1].append(node)
            stack.append(node)
        elif tok.nesting == -1:
            stack.pop()
        else:
            out.append([tok.type])
    return out


def prescribed(payload: dict[str, Any], order: list[str], ai: bool) -> list[Any]:
    def scalar(value: Any) -> list[Any]:
        if isinstance(value, bool):
            return [["paragraph", "true" if value else "false"]]
        if isinstance(value, str):
            return [["paragraph", p] for p in expected_text(value)]
        return [["paragraph", repr(value)]]

    out: list[Any] = []
    for name in order:
        out.append(["headingh2", name.replace("_", " ")])
        if name not in payload:
            out.append(["paragraph", "(not given)"])
        elif isinstance(payload[name], list):
            items = [["list_item", *scalar(v)] for v in payload[name]]
            out.append(["bullet_list", *items] if items else ["paragraph", "(empty)"])
        else:
            out.extend(scalar(payload[name]))
    if ai:
        out += [["hr"], ["paragraph", AI_SENTENCE]]
    return out


def check(payload: dict[str, Any], *, order: list[str] | None = None, ai: bool = True) -> bytes:
    data = render_markdown(payload, fields=order, ai=ai)
    assert data == render_markdown(payload, fields=order, ai=ai)  # a pure function
    assert b"\r" not in data and not data.startswith(b"\xef\xbb\xbf") and data.endswith(b"\n")
    assert not _VISIBLE.search(data.decode("utf-8"))
    assert parse(data) == prescribed(payload, order or sorted(payload), ai)
    return data


@pytest.mark.parametrize("text", HOSTILE)
def test_hostile_text_stays_text(text: str) -> None:
    check({"body": text})
    check({"items": [text, "plain", text]})
    check({"a": text, "b": [text], "c": text}, ai=False)


def test_generated_documents_have_exactly_the_prescribed_nodes() -> None:
    rng = random.Random(31)  # noqa: S311  (a reproducible test, not a secret)
    pieces = [*HOSTILE, *"#*-_+=>`~|[](){}<>!&\\.:$^\"' \t\n1aé漢", "word ", "\n\n", "\n"]
    for _ in range(3_000):
        payload: dict[str, Any] = {}
        for name in rng.sample(
            ["title", "Open_points", "a", "b_2", "Z", "notes"], rng.randint(1, 5)
        ):
            kind = rng.randrange(5)
            text = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 9)))
            payload[name] = (
                text if kind < 2 else [text, rng.random() < 0.5, rng.randint(-9, 9)] if kind == 2
                else rng.choice([0, -5, 1.5, 1e300, -2e-07, True, False]) if kind == 3
                else ["".join(rng.choices(pieces, k=4)) for _ in range(rng.randint(0, 4))]
            )  # fmt: skip
        check(payload, ai=rng.random() < 0.5)


def test_the_layout_of_a_document() -> None:
    data = check(
        {"title": "Plan B", "open_points": ["one", "two"], "ok": True, "n": -1.5},
        order=["title", "open_points", "ok", "n", "owner"],
    )
    assert data.decode() == (
        "## title\n\nPlan B\n\n## open points\n\n- one\n- two\n\n## ok\n\ntrue\n\n"
        "## n\n\n\\-1\\.5\n\n## owner\n\n\\(not given\\)\n\n---\n\n"
        "Prepared with AI assistance and approved by a person.\n"
    )


@pytest.mark.parametrize(
    "payload",
    [
        {}, [], "text", 3, None, {"a": None}, {"a": {"b": 1}}, {"a": [[1]]}, {"a": [None]},
        {"a": [{"b": 1}]}, {"_a": 1}, {"1a": 1}, {"a b": 1}, {"a-b": 1}, {"é": 1}, {"a\n": 1},
        {"a" * 65: 1}, {"": 1}, {"a": "\ud800"}, {"a": float("nan")}, {"a": float("inf")},
    ],
)  # fmt: skip
def test_other_shapes_are_refused(payload: Any) -> None:
    with pytest.raises(UnsupportedShape):
        render_markdown(payload)


def test_no_field_is_dropped_in_silence() -> None:
    with pytest.raises(UnsupportedShape):
        render_markdown({"a": 1, "b": 2}, fields=["a"])
    with pytest.raises(UnsupportedShape):  # a required field an edit removed
        render_markdown({"a": 1}, fields=["a", "b"], required=["b"])


def test_the_file_name_carries_no_data() -> None:
    assert file_name("brief", "ab" * 32) == "brief-abababababababab.md"
