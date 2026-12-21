"""Acceptance checks of the SDLC line, run out of the engine's process (ADR 0011).

A check file is architect-owned data in the repository: a top-level `CHECK = {...}` literal
naming a module, a function, how to build its argument and the cases (input, expected text).
The pack reads it with `ast.literal_eval` and never executes it. The code under test runs in
`_runner.py`, a separate process that receives only the inputs; this module compares the
outputs with the expected values. A run passes only when the runner wrote a report carrying
this run's nonce with one result per case, every result equals the expected text, and the
runner exited 0. An exit code alone never counts.

By default this is *not* an isolation boundary: the runner runs as the engine's user (see
docs/guarantees.md, "SDLC pack"). With a `Boundary` (opt-in, ADR 0014; `SeparateUser` runs it as
another unprivileged OS user) the runner is launched by `boundary.launch`; the judging is the
same.
"""

from __future__ import annotations

import ast
import contextlib
import json
import os
import secrets
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .paths import UnsafePathError

if TYPE_CHECKING:
    from .isolation import Boundary

MAX_CHECK_FILE_BYTES = 50_000
SANDBOX_TIMEOUT_S = 20
OUTPUT_LIMIT_BYTES = 1_000_000  # also the per-file write limit of the runner (RLIMIT_FSIZE)
RUNNER = Path(__file__).with_name("_runner.py")
_IDENT = r"^[A-Za-z_][A-Za-z0-9_]{0,63}$"
_MODULE = r"^[A-Za-z_][A-Za-z0-9_]{0,63}(\.[A-Za-z_][A-Za-z0-9_]{0,63}){0,4}$"

Short = Annotated[str, Field(max_length=200)]


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    input: Short
    expected: Short


class CheckSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    module: str = Field(pattern=_MODULE)
    function: str = Field(pattern=_IDENT)
    argument: Literal["str", "int", "decimal"]
    cases: list[Case] = Field(min_length=1, max_length=200)


def parse_check(source: bytes) -> CheckSpec:
    """The `CHECK` literal of a check file, read without executing anything."""
    try:
        tree = ast.parse(source.decode("utf-8"))
    except (UnicodeDecodeError, SyntaxError, ValueError, RecursionError, MemoryError):
        raise ValueError("the check file is not valid UTF-8 Python") from None
    found = [
        node.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "CHECK"
    ]
    if len(found) != 1:
        raise ValueError("the check file must assign CHECK exactly once at top level")
    try:
        data = ast.literal_eval(found[0])
    except (ValueError, TypeError, SyntaxError, RecursionError, MemoryError):
        raise ValueError("CHECK must be a plain literal") from None
    try:
        return CheckSpec.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"]) or "root"
        raise ValueError(f"invalid CHECK at {where}: {first['msg'][:120]}") from None


def _printable(text: str, limit: int) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)[:limit]


def _kill_group(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)


def _reap_marked(marker: str) -> int:
    """Best effort: kill processes that still carry this run's marker in their environment
    (children that left the process group with setsid). Linux only; a process that clears its
    environment, or a host where /proc is unavailable, escapes this."""
    proc = Path("/proc")
    if not proc.is_dir():
        return 0
    needle = marker.encode()
    killed = 0
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            env = (entry / "environ").read_bytes()
        except OSError:
            continue
        if needle in env.split(b"\0"):
            try:
                os.kill(int(entry.name), signal.SIGKILL)
                killed += 1
            except (ProcessLookupError, PermissionError):
                pass
    return killed


def runner_limits() -> dict[str, int]:
    """Resource limits the runner sets on itself before any repository code is imported."""
    return {
        "cpu_s": SANDBOX_TIMEOUT_S,
        "address_space_bytes": 1 << 30,
        "file_size_bytes": OUTPUT_LIMIT_BYTES,
        "open_files": 64,
        "processes": 0,
    }


def _request(nonce: str, spec: CheckSpec) -> dict[str, Any]:
    return {
        "nonce": nonce,
        "module": spec.module,
        "function": spec.function,
        "argument": spec.argument,
        "inputs": [c.input for c in spec.cases],  # never the expected values
        "limits": runner_limits(),
    }


def run_check(work: Path, spec: CheckSpec, boundary: Boundary | None = None) -> dict[str, Any]:
    """Run the cases against the code in `work` in a separate process and compare here.
    With `boundary`, the process runs as the boundary's OS user (ADR 0014)."""
    if os.name != "posix" or not hasattr(os, "killpg") or not sys.platform.startswith("linux"):
        # The runner's confinement (process groups, rlimits) is tested on Linux only. On macOS
        # its limits did not hold in CI (2026-12-21): refuse there too, never run unconfined.
        raise UnsafePathError(
            "check runs need a Linux host (the runner's limits are proven there only); "
            "use a Codespace, WSL2 or a Linux machine"
        )
    if boundary is not None:
        nonce = secrets.token_hex(16)
        run = boundary.launch(_request(nonce, spec), repo=work, timeout_s=SANDBOX_TIMEOUT_S)
        return _judge(spec, nonce, run.report, run.exit_code, run.timed_out, run.output_bytes)
    nonce = secrets.token_hex(16)
    marker = f"MAGISTER_SDLC_CHECK={nonce}"
    with tempfile.TemporaryDirectory(prefix="magister-sdlc-ctl-") as ctl_dir:
        ctl = Path(ctl_dir)
        request, result, output = ctl / "request.json", ctl / "result.json", ctl / "output.log"
        request.write_text(json.dumps(_request(nonce, spec)), encoding="utf-8")
        env = {
            "PATH": os.defpath,
            "LC_ALL": "C.UTF-8",
            "MAGISTER_SDLC_CHECK": nonce,
        }
        timed_out = False
        with open(output, "wb") as out:
            proc = subprocess.Popen(  # noqa: S603 - fixed interpreter and script, no shell
                [sys.executable, "-I", "-S", "-B", str(RUNNER), str(request), str(result)],
                cwd=work,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
                close_fds=True,
            )
            try:
                code = proc.wait(timeout=SANDBOX_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                timed_out = True
                code = -1
            finally:
                _kill_group(proc.pid)
                proc.wait()
                for _ in range(3):
                    if not _reap_marked(marker):
                        break
        output_bytes = output.stat().st_size
        report_raw = b""
        if result.is_file() and result.stat().st_size <= OUTPUT_LIMIT_BYTES:
            report_raw = result.read_bytes()
    return _judge(spec, nonce, report_raw, code, timed_out, output_bytes)


def _judge(
    spec: CheckSpec,
    nonce: str,
    raw: bytes,
    code: int,
    timed_out: bool,
    output_bytes: int,
) -> dict[str, Any]:
    problem = None
    results: list[dict[str, Any]] = []
    report: Any = None
    try:
        report = json.loads(raw.decode("utf-8", errors="replace")) if raw else None
    except (ValueError, RecursionError):
        report = None
    if timed_out:
        problem = f"timeout after {SANDBOX_TIMEOUT_S}s"
    elif not isinstance(report, dict) or report.get("nonce") != nonce:
        problem = "the runner wrote no report for this run (the code under test exited early?)"
    elif isinstance(report.get("import_error"), str):
        problem = "import failed: " + _printable(report["import_error"], 200)
    else:
        got = report.get("results")
        by_index = {}
        if isinstance(got, list):
            for item in got:
                if isinstance(item, dict) and isinstance(item.get("i"), int):
                    by_index[item["i"]] = item
        if (
            not isinstance(got, list)
            or len(got) != len(spec.cases)
            or len(by_index) != len(spec.cases)
        ):
            problem = f"the runner reported {len(by_index)} of {len(spec.cases)} cases"
        else:
            for i, case in enumerate(spec.cases):
                item = by_index.get(i, {})
                value, error = item.get("value"), item.get("error")
                ok = isinstance(value, str) and value == case.expected
                row: dict[str, Any] = {"input": case.input, "expected": case.expected, "ok": ok}
                if isinstance(value, str):
                    row["got"] = _printable(value, 200)
                else:
                    row["error"] = _printable(str(error), 200)
                results.append(row)
    if problem is None and code != 0:
        problem = f"the runner exited with code {code}"
    passed = problem is None and len(results) == len(spec.cases) and all(r["ok"] for r in results)
    if problem is None and not passed:
        problem = f"{sum(not r['ok'] for r in results)} of {len(results)} cases failed"
    return {
        "passed": passed,
        "cases_total": len(spec.cases),
        "cases_passed": sum(r["ok"] for r in results),
        "cases": results,
        "problem": problem,
        "exit_code": code,
        "output_bytes": output_bytes,  # raw output is not kept: it is untrusted and may leak
    }
