"""Test helpers. On POSIX hosts the line uses the SDLC pack's real out-of-process runner; on
other hosts (Windows development machines) `runner()` returns an in-process stand-in so the
line's logic can still be exercised. CI runs on Linux with the real runner."""

from __future__ import annotations

import importlib.util
import os
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

from magister_sdlc.api import CheckSpec

from magister_sdd.handlers import CheckRunner

POSIX = os.name == "posix" and hasattr(os, "killpg")


def inprocess_runner(work: Path, spec: CheckSpec) -> dict[str, Any]:
    """Imports the module under test in this process. Test-only: none of the runner's
    protections apply, which is why the demo never uses it."""
    name = f"_sdd_test_{abs(hash(str(work)))}"
    loaded = importlib.util.spec_from_file_location(
        name, work.joinpath(*spec.module.split(".")).with_suffix(".py")
    )
    assert loaded is not None and loaded.loader is not None
    module = importlib.util.module_from_spec(loaded)
    sys.modules[name] = module
    try:
        loaded.loader.exec_module(module)
        fn = getattr(module, spec.function)
        convert = {"str": str, "int": int, "decimal": Decimal}[spec.argument]
        rows = []
        for case in spec.cases:
            got = str(fn(convert(case.input)))
            rows.append(
                {
                    "input": case.input,
                    "expected": case.expected,
                    "ok": got == case.expected,
                    "got": got,
                }
            )
    finally:
        sys.modules.pop(name, None)
    passed = all(r["ok"] for r in rows)
    return {
        "passed": passed,
        "cases_total": len(rows),
        "cases_passed": sum(r["ok"] for r in rows),
        "cases": rows,
        "problem": None if passed else f"{sum(not r['ok'] for r in rows)} cases failed",
        "exit_code": 0,
        "output_bytes": 0,
    }


def runner() -> CheckRunner | None:
    """None (the real runner) on POSIX, the in-process stand-in elsewhere."""
    return None if POSIX else inprocess_runner
