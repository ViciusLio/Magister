"""The folder adapter's own safety (ADR 0031, decision 9), on real file systems. CI runs this
file and the contract suite on Linux, Windows and macOS."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from magister.connectors import ApprovedWrite, ConnectorError
from magister.connectors.folder import FolderConnector

WINDOWS = sys.platform == "win32"


def write_of(data: bytes) -> ApprovedWrite:
    digest = hashlib.sha256(data).hexdigest()
    return ApprovedWrite(f"brief-{digest[:16]}.md", data, digest, "k")


def refused(path: str | Path, *forbidden: Path) -> str:
    with pytest.raises(ConnectorError) as info:
        FolderConnector(path, forbidden=forbidden)
    assert info.value.certainty == "not_written"
    return info.value.code


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    path = tmp_path / "approved"
    path.mkdir()
    return path


@pytest.fixture
def connector(folder: Path) -> Iterator[FolderConnector]:
    made = FolderConnector(folder)
    yield made
    made.close()


def link_folder(link: Path, target: Path) -> None:
    """A junction on Windows (no privilege needed), a symbolic link elsewhere."""
    if WINDOWS:
        subprocess.run(  # noqa: S603
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],  # noqa: S607
            check=True,
            capture_output=True,
        )
    else:
        link.symlink_to(target, target_is_directory=True)


def test_the_folder_must_exist_be_absolute_and_be_a_folder(tmp_path: Path) -> None:
    assert refused(tmp_path / "nowhere") == "target_missing"
    assert not (tmp_path / "nowhere").exists()  # never created
    assert refused("relative/folder") == "target_unsafe"
    (tmp_path / "file").write_text("x")
    assert refused(tmp_path / "file") == "target_unsafe"
    assert refused(Path(tmp_path.anchor)) == "target_unsafe"  # a root
    assert refused("") == "target_unsafe"


@pytest.mark.parametrize(
    "path", [r"\\server\share\x", "//server/share/x", r"\\?\C:\Windows", r"\\.\C:\Windows"]
)
def test_network_and_device_paths_are_refused(path: str) -> None:
    assert refused(path) == "target_unsafe"


def test_a_link_or_junction_anywhere_in_the_path_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    (real / "inside").mkdir(parents=True)
    link = tmp_path / "link"
    link_folder(link, real)
    assert refused(link) == "target_unsafe"
    assert refused(link / "inside") == "target_unsafe"


def test_a_folder_replaced_by_a_link_after_startup_is_refused(tmp_path: Path) -> None:
    folder, other = tmp_path / "approved", tmp_path / "other"
    folder.mkdir()
    other.mkdir()
    connector = FolderConnector(folder)
    if WINDOWS:
        connector.close()
    folder.rename(tmp_path / "old")
    link_folder(folder, other)
    with pytest.raises(ConnectorError) as info:
        connector.put(write_of(b"x"))
    assert info.value.code == "target_unsafe"
    assert not list(other.iterdir()) and not list((tmp_path / "old").iterdir())
    connector.close()


def test_overlaps_are_refused_in_both_directions(tmp_path: Path) -> None:
    base = tmp_path / "base"
    folder, inside = base / "approved", base / "approved" / "deeper"
    inside.mkdir(parents=True)
    database = folder / "magister.db"
    assert refused(folder, folder) == "target_unsafe"
    assert refused(folder, base) == "target_unsafe"  # inside a protected folder
    assert refused(folder, inside) == "target_unsafe"  # contains one
    assert refused(folder, database) == "target_unsafe"  # also when the file is not there yet
    database.write_bytes(b"")
    assert refused(folder, database) == "target_unsafe"
    FolderConnector(folder, forbidden=[base / "server.yaml", base / "approved2"]).close()


def test_an_overlap_written_another_way_is_still_seen(tmp_path: Path) -> None:
    real = tmp_path / "Work Folder Long"
    (real / "approved").mkdir(parents=True)
    alias = tmp_path / "alias"
    link_folder(alias, real)
    assert refused(real / "approved", alias) == "target_unsafe"
    if WINDOWS:
        assert refused(real / "approved", Path(str(real).upper())) == "target_unsafe"


def test_a_link_planted_under_the_final_name_is_a_conflict(
    tmp_path: Path, folder: Path, connector: FolderConnector
) -> None:
    write = write_of(b"approved\n")
    victim = tmp_path / "victim.md"
    victim.write_bytes(write.data)
    try:
        (folder / write.name).symlink_to(victim)
    except OSError:
        pytest.skip("this account cannot create symbolic links")
    with pytest.raises(ConnectorError) as info:
        connector.put(write)
    assert info.value.code == "conflict"  # even though the bytes behind it are the same
    (folder / write.name).unlink()
    (folder / write.name).symlink_to(tmp_path / "dangling.md")
    with pytest.raises(ConnectorError):
        connector.put(write)
    assert not (tmp_path / "dangling.md").exists()


def test_a_folder_planted_under_the_final_name_is_a_conflict(
    folder: Path, connector: FolderConnector
) -> None:
    write = write_of(b"approved\n")
    (folder / write.name).mkdir()
    with pytest.raises(ConnectorError) as info:
        connector.put(write)
    assert info.value.code == "conflict"
    assert connector.leftovers() == []


def test_the_bytes_are_written_as_they_are(folder: Path, connector: FolderConnector) -> None:
    write = write_of("a\nb\r\nc \u00e8\n".encode())
    connector.put(write)
    assert (folder / write.name).read_bytes() == write.data
    assert [p.name for p in folder.iterdir()] == [write.name]  # no temporary file, no probe


def test_check_leaves_nothing_and_leftovers_are_only_listed(
    folder: Path, connector: FolderConnector
) -> None:
    connector.check()
    assert not list(folder.iterdir())
    (folder / ".magister-0011aabb.tmp").write_bytes(b"left by a crash")
    (folder / "someone-else.tmp").write_bytes(b"x")
    connector.check()
    assert [(item.name, item.size) for item in connector.leftovers()] == [
        (".magister-0011aabb.tmp", 15)
    ]
    assert (folder / ".magister-0011aabb.tmp").exists()


@pytest.mark.skipif(not WINDOWS, reason="Windows sharing rules")
def test_on_windows_the_open_folder_cannot_be_swapped(tmp_path: Path) -> None:
    parent = tmp_path / "parent"
    folder = parent / "approved"
    folder.mkdir(parents=True)
    connector = FolderConnector(folder)
    try:
        for attempt in (
            lambda: folder.rename(tmp_path / "x"),
            lambda: parent.rename(tmp_path / "y"),
            folder.rmdir,
        ):
            with pytest.raises(OSError):
                attempt()
        assert connector.put(write_of(b"x")).outcome == "created"
    finally:
        connector.close()
    folder.rename(tmp_path / "x")  # and free again once the server is gone


@pytest.mark.skipif(not WINDOWS, reason="Windows path length")
def test_a_path_too_long_for_windows_is_refused(tmp_path: Path) -> None:
    folder = tmp_path
    while len(str(folder)) < 225:
        folder = folder / ("d" * min(40, 235 - len(str(folder))))
    folder.mkdir(parents=True)
    connector = FolderConnector(folder)
    try:
        with pytest.raises(ConnectorError) as info:
            connector.put(write_of(b"x"))
        assert info.value.code == "target_unsafe"
    finally:
        connector.close()


@pytest.mark.skipif(WINDOWS, reason="POSIX permissions")
def test_a_read_only_folder_is_refused_by_the_system(folder: Path) -> None:
    if os.geteuid() == 0:  # type: ignore[attr-defined,unused-ignore]
        pytest.skip("root ignores permissions")
    connector = FolderConnector(folder)
    folder.chmod(0o555)
    try:
        for call in (connector.check, lambda: connector.put(write_of(b"x"))):
            with pytest.raises(ConnectorError) as info:
                call()
            assert (info.value.code, info.value.certainty) == ("permission_denied", "not_written")
    finally:
        folder.chmod(0o755)
        connector.close()
