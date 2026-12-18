"""The page "Your first line in 10 minutes" (EN and IT) runs as written (ADR 0028).

Blocks marked `<!-- doc-test: NAME -->` are extracted: YAML blocks become files, Python blocks
are executed, the `run` block's commands go through the CLI. The YAML line on the page must be
what `magister new line` writes, so the page and the template cannot drift apart.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import shlex
from pathlib import Path

import pytest

from magister.cli import main as cli

DOCS = Path(__file__).resolve().parents[1] / "docs"
PAGES = ("first-line.md", "first-line.it.md")
_BLOCK = re.compile(r"<!-- doc-test: (?P<name>[^>]+?) -->\n```[a-z]*\n(?P<body>.*?)```", re.S)


def blocks(page: str) -> dict[str, str]:
    text = (DOCS / page).read_text(encoding="utf-8")
    found = {m["name"]: m["body"] for m in _BLOCK.finditer(text)}
    assert set(found) == {
        "greet.line.yaml",
        "greet.answers.yaml",
        "decisions.yaml",
        "run",
        "hello.py",
        "hello.py (continued)",
        "yaml-in-python.py",
    }
    return found


def test_both_pages_show_the_same_code() -> None:
    assert blocks(PAGES[0]) == blocks(PAGES[1])


@pytest.mark.parametrize("page", PAGES)
def test_the_page_runs_as_written(
    page: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    found = blocks(page)
    monkeypatch.chdir(tmp_path)

    # the template the page shows is the one `magister new line` writes
    assert cli(["new", "line", "greet", "--dir", str(tmp_path)]) == 0
    written = (tmp_path / "greet.line.yaml").read_text(encoding="utf-8")
    body = "\n".join(ln for ln in written.splitlines() if not ln.startswith("# ")) + "\n"
    assert body == found["greet.line.yaml"]
    answers = (tmp_path / "greet.answers.yaml").read_text(encoding="utf-8")
    assert (
        "\n".join(ln for ln in answers.splitlines() if not ln.startswith("# ")) + "\n"
        == (found["greet.answers.yaml"])
    )
    (tmp_path / "decisions.yaml").write_text(found["decisions.yaml"], encoding="utf-8")

    assert cli(["check", "greet.line.yaml"]) == 0
    for command in found["run"].strip().splitlines():
        args = shlex.split(command, posix=True)
        assert args[0] == "magister"
        assert cli(args[1:]) == 0, command
    out = capsys.readouterr().out
    assert "vera rejected at review: make it shorter" in out
    assert "A shorter draft." in out and "OK" in out

    shown = io.StringIO()
    scope: dict[str, object] = {"__name__": "first_line"}
    with contextlib.redirect_stdout(shown):
        exec(found["hello.py"], scope)  # noqa: S102 - the page's own example
        exec(found["hello.py (continued)"], scope)  # noqa: S102
        exec(found["yaml-in-python.py"], {"__name__": "first_line_yaml"})  # noqa: S102
    lines = shown.getvalue().splitlines()
    assert lines[0] == "RunStatus.AWAITING_GATE"
    assert lines[1] == "RunStatus.COMPLETED"
    assert re.fullmatch(r"[0-9a-f]{16}", lines[2])
    assert lines[3] == "RunStatus.AWAITING_GATE"
    assert os.path.exists(tmp_path / "audit.db")
