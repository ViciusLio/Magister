"""Check the presentation pages in docs/presentation/ (standard library only).

1. Each English page has an Italian twin with the same number of slides (<section> elements).
2. No page loads anything from outside: no http(s) or protocol-relative URL in src, srcset,
   poster, data, a <link> href, CSS url() or @import; no <script src>, <iframe>, <object>,
   <embed>, external <link rel="stylesheet">, or <base>. Links a reader clicks (<a href>) are
   allowed.

Exit code 0 when every check passes, 1 otherwise. Usage: python check_presentation.py [DIR]
"""

from __future__ import annotations

import re
import sys
from html.parser import HTMLParser
from pathlib import Path

PAIRS = (
    ("magister.en.html", "magister.it.html"),
    ("demo.en.html", "demo.it.html"),
    ("making-of.en.html", "making-of.it.html"),
)
EXTERNAL = re.compile(r"^\s*(?:[a-z][a-z0-9+.-]*:)?//", re.IGNORECASE)
CSS_URL = re.compile(r"url\(\s*['\"]?\s*([^)'\"\s]+)", re.IGNORECASE)
CSS_IMPORT = re.compile(r"@import", re.IGNORECASE)
LOADING_ATTRS = {"src", "srcset", "poster", "data", "action", "formaction", "background"}
FORBIDDEN_TAGS = {"iframe", "object", "embed", "base", "frame", "portal"}


class Scan(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.sections = 0
        self.problems: list[str] = []
        self._in_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k.lower(): (v or "") for k, v in attrs}
        line = self.getpos()[0]
        if tag == "section":
            self.sections += 1
        if tag in FORBIDDEN_TAGS:
            self.problems.append(f"line {line}: <{tag}> is not allowed")
        if tag == "script" and "src" in values:
            self.problems.append(f"line {line}: <script src> loads code from a file")
        if tag == "link":
            href = values.get("href", "")
            if "stylesheet" in values.get("rel", "").lower() or EXTERNAL.match(href):
                self.problems.append(f"line {line}: <link href={href!r}> loads a resource")
        if tag == "meta" and values.get("http-equiv", "").lower() == "refresh":
            self.problems.append(f"line {line}: <meta http-equiv=refresh> is not allowed")
        for name, value in values.items():
            if name in LOADING_ATTRS:
                for part in value.split(","):
                    if EXTERNAL.match(part):
                        self.problems.append(
                            f"line {line}: {tag} {name} loads {part.strip()[:80]!r}"
                        )
            if name == "style":
                self._check_css(value, line)
        if tag == "style":
            self._in_style = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "style":
            self._in_style = False

    def handle_data(self, data: str) -> None:
        if self._in_style:
            self._check_css(data, self.getpos()[0])

    def _check_css(self, css: str, line: int) -> None:
        if CSS_IMPORT.search(css):
            self.problems.append(f"line {line}: CSS @import is not allowed")
        for url in CSS_URL.findall(css):
            if not url.lower().startswith("data:"):
                self.problems.append(f"line {line}: CSS url({url[:80]}) loads a resource")


def scan(path: Path) -> Scan:
    s = Scan()
    s.feed(path.read_text(encoding="utf-8"))
    s.close()
    return s


def check(directory: Path) -> list[str]:
    problems: list[str] = []
    pages = sorted(directory.glob("*.html"))
    if not pages:
        return [f"{directory}: no HTML pages found"]
    results = {p.name: scan(p) for p in pages}
    for name, result in results.items():
        problems += [f"{name}: {p}" for p in result.problems]
    for en, it in PAIRS:
        if en not in results or it not in results:
            problems.append(f"missing page: {en if en not in results else it}")
            continue
        a, b = results[en].sections, results[it].sections
        if a == 0:
            problems.append(f"{en}: no slides found")
        if a != b:
            problems.append(f"{en} has {a} slides but {it} has {b}")
    return problems


def main(argv: list[str]) -> int:
    directory = (
        Path(argv[1])
        if len(argv) > 1
        else Path(__file__).resolve().parents[2] / "docs" / "presentation"
    )
    problems = check(directory)
    for p in problems:
        print(f"FAIL  {p}")
    if not problems:
        for en, it in PAIRS:
            print(f"OK    {en} and {it}: {scan(directory / en).sections} slides each")
        print("OK    no page loads an external resource")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
