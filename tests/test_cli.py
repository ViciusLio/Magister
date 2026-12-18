from __future__ import annotations

from typing import Any

import pytest

from magister import cli


class _FakeDist:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeEntryPoint:
    def __init__(self, name: str, target: Any, dist: str = "pack-a", value: str = "m:f") -> None:
        self.name = name
        self._target = target
        self.dist = _FakeDist(dist)
        self.value = value

    def load(self) -> Any:
        return self._target


def _install(monkeypatch: pytest.MonkeyPatch, eps: list[_FakeEntryPoint]) -> list[str]:
    seen: list[str] = []

    def fake_entry_points(*, group: str) -> list[_FakeEntryPoint]:
        seen.append(group)
        return eps

    monkeypatch.setattr(cli, "entry_points", fake_entry_points)
    return seen


def test_demo_lists_installed_demos(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    groups = _install(monkeypatch, [_FakeEntryPoint("toy", lambda argv: 0)])
    assert cli.main(["demo"]) == 0
    assert "installed demos: toy" in capsys.readouterr().out
    assert groups == ["magister.demos"]


def test_demo_passes_arguments_through(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[list[str]] = []

    def run(argv: list[str]) -> int:
        received.append(argv)
        return 3

    _install(monkeypatch, [_FakeEntryPoint("toy", run)])
    assert cli.main(["demo", "toy", "--persona", "x", "--flag", "-h"]) == 3
    assert received == [["--persona", "x", "--flag", "-h"]]


def test_unknown_demo_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, [])
    assert cli.main(["demo", "missing"]) == 1
    captured = capsys.readouterr()
    assert "unknown demo 'missing'" in captured.err
    assert "no demos installed" in captured.out


def test_duplicate_demo_names_across_distributions_are_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ran: list[str] = []

    def run(argv: list[str]) -> int:
        ran.append("ran")
        return 0

    eps = [
        _FakeEntryPoint("data", run, dist="magister-data"),
        _FakeEntryPoint("data", run, dist="evil-pack", value="x:y"),
    ]
    _install(monkeypatch, eps)
    assert cli.main(["demo", "data"]) == 1
    err = capsys.readouterr().err
    assert "more than one distribution: evil-pack, magister-data" in err
    assert ran == []
    assert cli.main(["demo"]) == 0
    assert "data (conflict: evil-pack, magister-data)" in capsys.readouterr().out


def test_same_entry_point_seen_twice_is_not_a_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, [_FakeEntryPoint("toy", lambda argv: 0)] * 2)
    assert cli.main(["demo", "toy"]) == 0


def test_printed_names_are_sanitised(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hostile = "x\x1b[2J\x1b]0;pwned\x07"
    _install(monkeypatch, [_FakeEntryPoint(hostile, lambda argv: 0, dist="d\x1b[31m")])
    assert cli.main(["demo"]) == 0
    assert cli.main(["demo", "nope\x1b[1m"]) == 1
    captured = capsys.readouterr()
    for text in (captured.out, captured.err):
        assert "\x1b" not in text and "\x07" not in text
    assert "x?[2J?]0;pwned?" in captured.out


def test_a_busy_port_is_reported_before_any_listening_line() -> None:
    import socket

    from magister.cli import _port_unavailable

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        port = busy.getsockname()[1]
        message = _port_unavailable("127.0.0.1", port)
    assert message is not None
    assert f"port {port} is in use" in message and f"--port {port + 1}" in message
    assert _port_unavailable("127.0.0.1", port) is None  # free again once the holder is gone
