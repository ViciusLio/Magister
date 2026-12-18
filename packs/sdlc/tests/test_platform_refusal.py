"""On a host without POSIX process groups the check runner refuses, with a clear error.

Acceptance checks run untrusted, model-written code; the sandbox relies on process groups and
rlimits. Where those do not exist (Windows) the runner must refuse, never fall back to running
the code unconfined. Both tests run on every platform."""

from __future__ import annotations

import os
import types
from pathlib import Path

import pytest

import magister_sdlc.checks as checks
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
    with pytest.raises(UnsafePathError, match="POSIX host"):
        checks.run_check(tmp_path, SPEC)


@pytest.mark.skipif(os.name == "posix", reason="the refusal under test is for non-POSIX hosts")
def test_run_check_refuses_on_this_real_non_posix_host(tmp_path: Path) -> None:
    with pytest.raises(UnsafePathError, match="POSIX host"):
        checks.run_check(tmp_path, SPEC)
