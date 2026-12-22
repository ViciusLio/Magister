"""The `Connector` contract (ADR 0031, "The contract suite"): every implementation passes the
same cases. To put a new one under contract, add a `Rig` to `RIGS`.

The cases that only make sense for a folder (links, junctions, identity, overlaps) are in
`tests/test_connector_folder.py`."""

from __future__ import annotations

import errno
import hashlib
import logging
import os
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from magister.connectors import CODES, ApprovedWrite, Connector, ConnectorError, Receipt
from magister.connectors.folder import FolderConnector

from .connector_fakes import MemoryConnector

SECRET = "planted-secret-7f3a"
LIMIT = 4096


class Crash(BaseException):
    """The process dies: nothing may catch it."""


def approved(data: bytes, prefix: str = "brief", name: str | None = None) -> ApprovedWrite:
    digest = hashlib.sha256(data).hexdigest()
    return ApprovedWrite(
        name=name or f"{prefix}-{digest[:16]}.md", data=data, content_sha256=digest, key="k" * 64
    )


class Rig:
    """What a test needs around one implementation."""

    connector: Any
    steps: tuple[str, ...]  # methods a crash or an error is injected around

    def read(self, name: str) -> bytes | None:
        raise NotImplementedError

    def plant(self, name: str, data: bytes) -> None:
        raise NotImplementedError

    def reopen(self) -> Any:
        """A new instance on the same target: the process was restarted."""
        raise NotImplementedError

    def remove_target(self) -> None:
        raise NotImplementedError

    def swap_target(self) -> None:
        raise NotImplementedError

    def deny_writes(self) -> None:
        raise NotImplementedError

    def close(self) -> None: ...


class MemoryRig(Rig):
    steps = ("_stage", "_commit", "_read")

    def __init__(self, _: Path) -> None:
        self.connector = MemoryConnector(max_write_bytes=LIMIT)

    def read(self, name: str) -> bytes | None:
        return self.connector.files.get(name)  # type: ignore[no-any-return]

    def plant(self, name: str, data: bytes) -> None:
        self.connector.files[name] = data

    def reopen(self) -> Any:
        new = MemoryConnector(max_write_bytes=LIMIT)
        new.files = self.connector.files
        self.connector = new
        return new

    def remove_target(self) -> None:
        self.connector.present = False

    def swap_target(self) -> None:
        self.connector.generation += 1

    def deny_writes(self) -> None:
        self.connector.writable = False


class FolderRig(Rig):
    steps = ("_create_temp", "_fill", "_publish", "_discard", "_read_final")

    def __init__(self, tmp_path: Path) -> None:
        self.folder = tmp_path / f"{SECRET}-folder"
        self.folder.mkdir()
        self.connector = FolderConnector(self.folder, max_write_bytes=LIMIT)

    def read(self, name: str) -> bytes | None:
        path = self.folder / name
        return path.read_bytes() if path.exists() else None

    def plant(self, name: str, data: bytes) -> None:
        (self.folder / name).write_bytes(data)

    def reopen(self) -> Any:
        self.connector.close()
        self.connector = FolderConnector(self.folder, max_write_bytes=LIMIT)
        return self.connector

    def remove_target(self) -> None:
        if os.name == "nt":
            self.connector.close()  # its own handle refuses the removal (tested apart)
        for item in self.folder.iterdir():
            item.unlink()
        self.folder.rmdir()

    def swap_target(self) -> None:
        if os.name == "nt":
            self.connector.close()
        self.folder.rename(self.folder.with_name("moved-away"))
        self.folder.mkdir()

    def deny_writes(self) -> None:
        def refused(*_: Any, **__: Any) -> Any:
            raise PermissionError(errno.EACCES, f"denied {SECRET}", str(self.folder))

        self.connector._create_temp = refused

    def close(self) -> None:
        self.connector.close()


RIGS: dict[str, Callable[[Path], Rig]] = {"memory": MemoryRig, "folder": FolderRig}


@pytest.fixture(params=list(RIGS))
def rig(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Rig]:
    made = RIGS[request.param](tmp_path)
    yield made
    made.close()


def refusal(connector: Any, write: ApprovedWrite) -> ConnectorError:
    with pytest.raises(ConnectorError) as info:
        connector.put(write)
    return info.value


def test_it_is_a_connector(rig: Rig) -> None:
    typed: Connector = rig.connector
    assert typed.kind and typed.target() == typed.target() and typed.max_write_bytes == LIMIT
    typed.check()


def test_1_a_write_to_an_empty_target_is_created_and_reads_back(rig: Rig) -> None:
    write = approved("héllo\n".encode())
    assert rig.connector.put(write) == Receipt("created")
    data = rig.read(write.name)
    assert data is not None and hashlib.sha256(data).hexdigest() == write.content_sha256


def test_2_the_same_again_is_already_present_and_other_bytes_are_a_conflict(rig: Rig) -> None:
    write = approved(b"one\n")
    rig.connector.put(write)
    assert rig.connector.put(write) == Receipt("already_present")
    other = approved(b"two\n", name=write.name)
    error = refusal(rig.connector, other)
    assert (error.code, error.certainty) == ("conflict", "not_written")
    same_size = approved(b"onE\n", name=write.name)
    assert refusal(rig.connector, same_size).code == "conflict"
    assert rig.read(write.name) == b"one\n"


@pytest.mark.parametrize("different", [False, True])
def test_3_of_concurrent_writes_exactly_one_creates(rig: Rig, different: bool) -> None:
    n = 12
    name = approved(b"x").name
    writes = [approved(b"body %d\n" % (i if different else 0), name=name) for i in range(n)]
    barrier, outcomes = threading.Barrier(n), [""] * n

    def go(i: int) -> None:
        barrier.wait()
        try:
            outcomes[i] = rig.connector.put(writes[i]).outcome
        except ConnectorError as exc:
            outcomes[i] = exc.code

    threads = [threading.Thread(target=go, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert outcomes.count("created") == 1
    assert outcomes.count("conflict" if different else "already_present") == n - 1
    assert rig.read(name) == writes[outcomes.index("created")].data


def test_4_bytes_over_the_limit_are_refused_never_cut(rig: Rig) -> None:
    fits, over = approved(b"a" * LIMIT), approved(b"b" * (LIMIT + 1))
    assert rig.connector.put(fits).outcome == "created"
    assert refusal(rig.connector, over).code == "too_large"
    assert rig.read(over.name) is None


@pytest.mark.parametrize(
    "name",
    [
        "", ".", "..", "../up.md", "a/b.md", "a\\b.md", "/etc/x.md", "C:x.md", "x.md:stream",
        "x.md.", "x.md ", "con.md", "CON", "nul.md", "com1.md", "lpt9.md", "x.txt", ".hidden.md",
        "a\x00.md", "a\n.md", "\\\\server\\share\\a.md", "\\\\?\\C:\\a.md", "\\\\.\\pipe\\a.md",
        "é.md", "x" * 300 + ".md", "x.md\n",
    ],
)  # fmt: skip
def test_5_unsafe_names_are_refused(rig: Rig, name: str) -> None:
    if isinstance(rig, MemoryRig) and name in ("con.md", "nul.md", "com1.md", "lpt9.md"):
        pytest.skip("a reserved name means nothing in memory")
    data = b"x"
    write = ApprovedWrite(name, data, hashlib.sha256(data).hexdigest(), "k")
    error = refusal(rig.connector, write)
    assert (error.code, error.certainty) == ("target_unsafe", "not_written")


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("index", range(5))
def test_6_an_interruption_leaves_no_partial_file_and_a_repeat_converges(
    rig: Rig, index: int, when: str
) -> None:
    if index >= len(rig.steps):
        pytest.skip("fewer steps")
    step = rig.steps[index]
    real = getattr(rig.connector, step)
    fired: list[str] = []

    def dies(*args: Any, **kwargs: Any) -> Any:
        fired.append(step)
        if when == "after":
            real(*args, **kwargs)
        raise Crash

    setattr(rig.connector, step, dies)
    write = approved(b"all or nothing\n" * 50)
    with pytest.raises(Crash):
        rig.connector.put(write)
    assert fired
    assert rig.read(write.name) in (None, write.data)
    again = rig.reopen().put(write)
    assert again.outcome in ("created", "already_present")
    assert rig.read(write.name) == write.data


@pytest.mark.parametrize("index", range(5))
@pytest.mark.parametrize("number", [errno.EACCES, errno.ENOSPC, errno.EIO])
def test_7_every_failure_is_a_code_and_never_leaks(
    rig: Rig, index: int, number: int, caplog: pytest.LogCaptureFixture
) -> None:
    if isinstance(rig, MemoryRig) or index >= len(rig.steps):
        pytest.skip("no operating system underneath")
    caplog.set_level(logging.DEBUG)
    step = rig.steps[index]

    def fails(*_: Any, **__: Any) -> Any:
        raise OSError(number, f"{SECRET} the approved content", f"/home/{SECRET}/x")

    setattr(rig.connector, step, fails)
    write = approved(b"the approved content\n")
    try:
        outcome = rig.connector.put(write).outcome
    except ConnectorError as exc:
        assert exc.code in CODES and exc.certainty in ("not_written", "unknown")
        for text in (str(exc), repr(exc), str(exc.args), caplog.text):
            assert SECRET not in text and "approved content" not in text
        assert exc.__cause__ is None and exc.__suppress_context__
        if exc.certainty == "not_written":
            assert rig.read(write.name) is None
    else:  # only the clean-up of the temporary file may fail without consequence
        assert step == "_discard" and outcome == "created" and rig.read(write.name) == write.data


def test_7_error_codes_are_a_fixed_list() -> None:
    with pytest.raises(ValueError, match="code"):
        ConnectorError("something else", "not_written")
    with pytest.raises(ValueError, match="certainty"):
        ConnectorError("internal", "maybe")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="outcome"):
        Receipt("fine")  # type: ignore[arg-type]
    assert SECRET not in repr(approved(SECRET.encode()))


def test_8_a_target_that_changed_after_startup_is_refused(rig: Rig) -> None:
    rig.swap_target()
    write = approved(b"x\n")
    error = refusal(rig.connector, write)
    assert (error.code, error.certainty) == ("target_changed", "not_written")
    with pytest.raises(ConnectorError, match="target_changed"):
        rig.connector.check()
    assert rig.read(write.name) is None
    assert rig.reopen().put(write).outcome == "created"  # a restart takes the new identity


def test_9_a_missing_or_read_only_target_fails_check_and_put(rig: Rig) -> None:
    rig.deny_writes()
    for call in (rig.connector.check, lambda: rig.connector.put(approved(b"x\n"))):
        with pytest.raises(ConnectorError) as info:
            call()
        assert (info.value.code, info.value.certainty) == ("permission_denied", "not_written")
    rig.remove_target()
    for call in (rig.connector.check, lambda: rig.connector.put(approved(b"x\n"))):
        with pytest.raises(ConnectorError) as info:
            call()
        assert (info.value.code, info.value.certainty) == ("target_missing", "not_written")


def test_10_a_wrong_file_under_the_final_name_is_reported_never_touched(rig: Rig) -> None:
    write = approved(b"right\n")
    rig.connector.put(write)
    name = "_read" if isinstance(rig, MemoryRig) else "_read_final"
    setattr(rig.connector, name, lambda *_: b"wrong\n")
    second = approved(b"second\n")
    error = refusal(rig.connector, second)
    assert (error.code, error.certainty) == ("verify_failed", "unknown")
    assert rig.read(second.name) == b"second\n"  # left where it is
    fresh = rig.reopen()
    rig.plant(write.name, b"tampered\n")
    assert refusal(fresh, write).code == "conflict"
    assert rig.read(write.name) == b"tampered\n"
