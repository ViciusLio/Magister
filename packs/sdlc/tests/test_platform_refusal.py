"""On a host other than Linux the check runner refuses, with a clear error.

Acceptance checks run untrusted, model-written code; the sandbox relies on process groups and
rlimits. Where those do not exist (Windows), or where they did not hold when tried (macOS, in CI
on 2026-12-21), the runner must refuse, never fall back to running the code unconfined. The first
three tests run on every platform."""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

import magister_sdlc.checks as checks
import magister_sdlc.isolation as isolation
from magister_sdlc.checks import Case, CheckSpec
from magister_sdlc.paths import UnsafePathError

SPEC = CheckSpec(
    module="pricing",
    function="price",
    argument="int",
    cases=[Case(input="1", expected="1")],
)


def test_run_check_refuses_a_non_posix_host_without_running_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pricing.py").write_text("raise SystemExit('must never run')\n", encoding="utf-8")
    # A stand-in for a Windows host: only `name` is read before the refusal.
    monkeypatch.setattr(checks, "os", types.SimpleNamespace(name="nt"))
    with pytest.raises(UnsafePathError, match="Linux host"):
        checks.run_check(tmp_path, SPEC)


def test_run_check_refuses_a_macos_host_without_running_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pricing.py").write_text("raise SystemExit('must never run')\n", encoding="utf-8")
    # A stand-in for macOS: POSIX, with process groups, but not Linux.
    monkeypatch.setattr(checks, "os", types.SimpleNamespace(name="posix", killpg=lambda *a: None))
    monkeypatch.setattr(checks, "sys", types.SimpleNamespace(platform="darwin"))
    with pytest.raises(UnsafePathError, match="Linux host"):
        checks.run_check(tmp_path, SPEC)


def test_the_no_boundary_prefix_refuses_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(isolation, "os", types.SimpleNamespace(name="posix"))
    monkeypatch.setattr(isolation, "sys", types.SimpleNamespace(platform="darwin"))
    with pytest.raises(isolation.BoundaryError, match="Linux host"):
        isolation.NoBoundary().prefix()


@pytest.mark.skipif(
    sys.platform.startswith("linux"), reason="the refusal under test is for hosts other than Linux"
)
def test_run_check_refuses_on_this_real_host(tmp_path: Path) -> None:
    with pytest.raises(UnsafePathError, match="Linux host"):
        checks.run_check(tmp_path, SPEC)
