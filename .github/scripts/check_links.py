"""Check the relative links and anchors in the repository's Markdown files (standard library only).

For every Markdown file tracked by git (or, outside a git checkout, every *.md under the root):

1. Each relative link target exists: `[text](path)`, `[text](path#anchor)`, reference
   definitions `[id]: path`, and `<a href>` / `<img src>` written as HTML inside Markdown.
2. Each anchor exists in its target: in a Markdown file, a heading (GitHub's slug rules, with
   `-1`, `-2` suffixes for repeated headings) or an explicit `id`/`name` attribute; in an HTML
   file, an `id` or `name` attribute. `#anchor` alone refers to the file itself.

External links (http, https, mailto and any other scheme) are not fetched: CI must not depend
on other people's servers. Links inside fenced code blocks and inline code are ignored.

Links that wait for an open pull request (a file that only exists on its branch) are listed in
`links-pending.txt` next to this script, one per line: `SOURCE TARGET  # coming in PR #N`. They
are reported as warnings, not errors. An entry that resolves, or that no longer matches any
link, is an error, so the list is emptied as the pull requests merge.

Exit code 0 when every link resolves, 1 otherwise. Usage: python check_links.py [ROOT]
"""

from __future__ import annotations

import re
import subprocess
import sys
from functools import cache
from pathlib import Path
from urllib.parse import unquote

SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
INLINE_CODE = re.compile(r"(`+)(?:(?!\1).)+?\1")
# [text](target "title") and ![alt](target); the text may hold one level of brackets.
INLINE_LINK = re.compile(
    r"!?\[(?:[^\[\]]|\[[^\[\]]*\])*\]\(\s*<?([^)\s>]*)>?(?:\s+\"[^\"]*\")?\s*\)"
)
REF_DEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?(\S+?)>?(?:\s+.*)?$")
HTML_LINK = re.compile(r"<(?:a|img)\b[^>]*?\b(?:href|src)\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
SETEXT = re.compile(r"^\s{0,3}(=+|-+)\s*$")
ID_ATTR = re.compile(r"\b(?:id|name)\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", ".claude", "privato"}


def markdown_files(root: Path) -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--", "*.md"],  # noqa: S607
            cwd=root,
            capture_output=True,
            check=True,
        ).stdout
        files = [root / name for name in out.decode("utf-8").split("\0") if name]
    except (OSError, subprocess.CalledProcessError):
        files = list(root.rglob("*.md"))
    return sorted(
        f
        for f in files
        if f.is_file() and not SKIP_DIRS.intersection(f.relative_to(root).parts[:-1])
    )


def prose_lines(text: str, *, strip_code: bool = True) -> list[tuple[int, str]]:
    """Lines outside fenced code blocks, with inline code removed unless strip_code is False."""
    lines: list[tuple[int, str]] = []
    fence: str | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        match = FENCE.match(line)
        if match:
            marker = match.group(1)
            if fence is None:
                fence = marker[0] * len(marker)
            elif marker.startswith(fence):
                fence = None
            continue
        if fence is None:
            lines.append((number, INLINE_CODE.sub("", line) if strip_code else line))
    return lines


def slug(heading: str) -> str:
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)  # links keep their text
    text = re.sub(r"<[^>]+>", "", text)  # inline HTML
    text = text.replace("`", "").replace("*", "")
    text = text.strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


@cache
def anchors(path: Path) -> frozenset[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    found = {a for a in ID_ATTR.findall(text)}
    if path.suffix.lower() not in {".md", ".markdown"}:
        return frozenset(found)
    seen: dict[str, int] = {}
    previous = ""
    for _, line in prose_lines(text, strip_code=False):
        match = HEADING.match(line)
        title = match.group(2) if match else None
        if title is None and previous.strip() and SETEXT.match(line):
            title = previous.strip()
        previous = line
        if title is None:
            continue
        base = slug(title)
        count = seen.get(base, 0)
        seen[base] = count + 1
        found.add(base if count == 0 else f"{base}-{count}")
    return frozenset(found)


def targets(text: str) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for number, line in prose_lines(text):
        found += [(number, t) for t in INLINE_LINK.findall(line)]
        found += [(number, t) for t in HTML_LINK.findall(line)]
        match = REF_DEF.match(line)
        if match:
            found.append((number, match.group(1)))
    return found


def pending_links(root: Path) -> dict[tuple[str, str], str]:
    path = root / ".github" / "scripts" / "links-pending.txt"
    entries: dict[tuple[str, str], str] = {}
    if not path.exists():
        return entries
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("#") or not line.strip():
            continue
        # the reason starts at a "#" preceded by whitespace; a target's anchor has none
        body, _, reason = re.split(r"\s+(#)", line, maxsplit=1) if " #" in line else (line, "", "")
        source, target = body.split()
        entries[(source, target)] = reason.strip()
    return entries


def check(root: Path) -> list[str]:
    """Return every broken link as `file:line: problem`."""
    return [problem for _, _, problem in broken_links(root)]


def broken_links(root: Path) -> list[tuple[str, str, str]]:
    errors: list[tuple[str, str, str]] = []
    for source in markdown_files(root):
        rel = source.relative_to(root).as_posix()
        for number, target in targets(source.read_text(encoding="utf-8", errors="replace")):
            if not target or SCHEME.match(target) or target.startswith("//"):
                continue
            path_part, _, anchor = target.partition("#")
            path_part = unquote(path_part.split("?", 1)[0])
            if path_part.startswith("/"):
                resolved = root / path_part.lstrip("/")
            else:
                resolved = (source.parent / path_part) if path_part else source
            if not resolved.exists():
                errors.append((rel, target, f"{rel}:{number}: missing target {target}"))
                continue
            if not anchor or resolved.is_dir():
                continue
            if resolved.suffix.lower() not in {".md", ".markdown", ".html", ".htm"}:
                continue
            if unquote(anchor) not in anchors(resolved.resolve()):
                problem = f"{rel}:{number}: missing anchor #{anchor} in {target}"
                errors.append((rel, target, problem))
    return errors


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else ".").resolve()
    pending = pending_links(root)
    errors: list[str] = []
    waiting: set[tuple[str, str]] = set()
    for source, target, problem in broken_links(root):
        if (source, target) in pending:
            waiting.add((source, target))
            print(f"warning: {problem} ({pending[(source, target)]})")
        else:
            errors.append(problem)
    for key in sorted(set(pending) - waiting):
        errors.append(
            f"links-pending.txt: {key[0]} {key[1]} now resolves or is gone; remove the entry"
        )
    for error in errors:
        print(error)
    count = len(markdown_files(root))
    if errors:
        print(f"{len(errors)} broken link(s) in {count} Markdown file(s)")
        return 1
    print(f"all relative links and anchors resolve in {count} Markdown file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
