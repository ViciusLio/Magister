from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from magister.cli import main as magister_cli

from magister_data import run_scenario


def test_out_pointing_at_a_file_is_a_clean_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "file.txt"
    target.write_text("keep", encoding="utf-8")
    assert magister_cli(["demo", "data", "--out", str(target)]) == 1
    captured = capsys.readouterr()
    assert "is not a folder" in captured.err and "Traceback" not in captured.err
    assert target.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("name", ["incoming", "staging", "published", "audit.db", "report.html"])
def test_symlinked_outputs_are_refused(
    tmp_path: Path, name: str, make_dir_symlink: Callable[[Path, Path], None]
) -> None:
    ws = tmp_path / "ws"
    run_scenario(ws, persona="absent")  # a genuine previous demo folder
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "precious.txt").write_text("keep", encoding="utf-8")
    victim = ws / name
    if victim.is_dir():
        for item in victim.iterdir():
            item.unlink()
        victim.rmdir()
    else:
        victim.unlink(missing_ok=True)
    make_dir_symlink(victim, elsewhere)
    with pytest.raises(ValueError, match="symbolic links"):
        run_scenario(ws, persona="absent")
    assert (elsewhere / "precious.txt").read_text(encoding="utf-8") == "keep"


def test_marker_alone_does_not_allow_deleting_foreign_entries(tmp_path: Path) -> None:
    run_scenario(tmp_path, persona="absent")
    (tmp_path / "notes.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(ValueError, match=r"did not create: 'notes\.txt'"):
        run_scenario(tmp_path, persona="absent")
    assert (tmp_path / "notes.txt").is_file() and (tmp_path / "audit.db").is_file()

    (tmp_path / "notes.txt").unlink()
    (tmp_path / "incoming" / "thesis.docx").write_text("mine", encoding="utf-8")
    with pytest.raises(ValueError, match=r"incoming/thesis\.docx"):
        run_scenario(tmp_path, persona="absent")
    assert (tmp_path / "incoming" / "thesis.docx").is_file()
    assert len(list((tmp_path / "incoming").glob("*.csv"))) == 9  # nothing was deleted


def test_previous_demo_folder_is_reused(tmp_path: Path) -> None:
    first = run_scenario(tmp_path, persona="careful")
    assert first.published
    second = run_scenario(tmp_path, persona="hasty")
    assert not second.published and not (tmp_path / "published").exists()
