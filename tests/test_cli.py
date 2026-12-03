from __future__ import annotations

from typing import Any

import pytest

from magister import cli


class _FakeEntryPoint:
    def __init__(self, name: str, target: Any) -> None:
        self.name = name
        self._target = target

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
