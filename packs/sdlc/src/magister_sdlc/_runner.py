"""Check runner of the SDLC pack (ADR 0011). Runs in its own process, never in the engine's.

Started as `python -I -S -B _runner.py REQUEST RESULT` with the throw-away copy of the
repository as working directory. It receives the check's *inputs only*, never the expected
values: it imports the module under test, calls the function on each input and writes
`str(result)` (or the exception type) to RESULT with the request's nonce. The engine process
compares; a patch that exits early, fakes equality or prints "PASS" proves nothing.

Standard library only. The repository is appended to `sys.path` after the standard library,
so a file in the repository cannot shadow a standard module. Resource limits are set here,
before any repository code is imported (not with `preexec_fn`, which is unsafe in a threaded
host such as the Control Room).

Isolated mode (ADR 0014), started through the check boundary as another OS user:
- `_runner.py --isolated STAGE`: the request is read from stdin (then stdin is replaced by
  /dev/null), the report goes to the original stdout, and the code's own stdout and stderr go
  to stderr. A check request copies `STAGE/repo` into a new folder this user owns and runs
  there; a probe request runs the boundary self-test (`_probe`) and imports no repository code.
- `_runner.py --cleanup`: kills every other process of this user and removes its work folders.
"""

import contextlib
import importlib
import json
import os
import resource
import shutil
import signal
import socket
import sys
import tempfile
from collections.abc import Callable
from decimal import Decimal
from functools import partial
from typing import Any

_VALUE_CHARS = 200
WORK_PREFIX = "magister-sdlc-check-"


def _limit(which: int, value: int) -> None:
    _soft, hard = resource.getrlimit(which)
    if hard != resource.RLIM_INFINITY:
        value = min(value, hard)
    resource.setrlimit(which, (value, value))


def _apply_limits(lim: dict[str, Any]) -> None:
    _limit(resource.RLIMIT_CORE, 0)
    _limit(resource.RLIMIT_CPU, int(lim["cpu_s"]))
    _limit(resource.RLIMIT_AS, int(lim["address_space_bytes"]))
    _limit(resource.RLIMIT_FSIZE, int(lim["file_size_bytes"]))
    _limit(resource.RLIMIT_NOFILE, int(lim["open_files"]))
    _limit(resource.RLIMIT_NPROC, int(lim["processes"]))


def _text(value: object) -> str:
    try:
        text = str(value)
    except Exception as exc:  # any failure of untrusted __str__ is a result
        text = f"<str() raised {type(exc).__name__}>"
    return text[:_VALUE_CHARS]


def _run_cases(request: dict[str, Any]) -> dict[str, Any]:
    convert = {"str": str, "int": int, "decimal": Decimal}[request["argument"]]
    report: dict[str, Any] = {}
    sys.path.append(os.getcwd())
    try:
        module = importlib.import_module(request["module"])
        function = getattr(module, request["function"])
    except BaseException as exc:  # SystemExit at import is a failure too
        report["import_error"] = f"{type(exc).__name__}: {_text(exc)}"
    else:
        results: list[dict[str, Any]] = []
        for i, given in enumerate(request["inputs"]):
            try:
                results.append({"i": i, "value": _text(function(convert(given)))})
            except BaseException as exc:  # recorded per case
                results.append({"i": i, "error": f"{type(exc).__name__}: {_text(exc)}"})
        report["results"] = results
    return report


def main() -> None:
    request_path, result_path = sys.argv[1], sys.argv[2]
    with open(request_path, encoding="utf-8") as fh:
        request = json.load(fh)
    out = open(result_path, "w", encoding="utf-8")  # noqa: SIM115 - kept open past the limits
    _apply_limits(request["limits"])
    report: dict[str, Any] = {"nonce": request["nonce"], "results": []}
    report.update(_run_cases(request))
    sys.stdout.flush()
    sys.stderr.flush()
    out.write(json.dumps(report))
    out.close()
    os._exit(0)  # no atexit hooks of the code under test after the report is written


# ------------------------------------------------------------------ isolated mode (ADR 0014)
def _denied(action: Callable[[], None]) -> str:
    """'denied: <error>' when the action raised OSError, 'allowed' when it succeeded."""
    try:
        action()
    except OSError as exc:
        return f"denied: {type(exc).__name__}"
    return "allowed"


def _read(path: str) -> None:
    if os.path.isdir(path):
        os.listdir(path)
        return
    with open(path, "rb") as fh:
        fh.read(1)


def _create(path: str) -> None:
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))


def _connect(family_name: str, kind: str, host: str, port: int) -> None:
    family = socket.AF_INET6 if family_name == "inet6" else socket.AF_INET
    sock_type = socket.SOCK_DGRAM if kind == "udp" else socket.SOCK_STREAM
    with socket.socket(family, sock_type) as s:
        s.settimeout(1.5)
        if kind == "udp":
            s.sendto(b"magister-probe", (host, port))
        else:
            s.connect((host, port))


def _connect_unix(path: str) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(1.5)
        s.connect(path)


def _probe(spec: dict[str, Any]) -> dict[str, Any]:
    """The boundary self-test, run by this trusted script before any repository code exists
    in this process. Reports what this process could do; it never returns what it read."""
    return {
        "uid": os.getuid(),
        "euid": os.geteuid(),
        "gid": os.getgid(),
        "groups": sorted(set(os.getgroups())),
        "env_keys": sorted(os.environ),
        "read": {k: _denied(partial(_read, p)) for k, p in spec["read"].items()},
        "write": {k: _denied(partial(_create, p)) for k, p in spec["write"].items()},
        "connect": {
            k: _denied(partial(_connect, t[0], t[1], t[2], int(t[3])))
            for k, t in spec["connect"].items()
        },
        "unix": {k: _denied(partial(_connect_unix, p)) for k, p in spec["unix"].items()},
        "nproc_limit": resource.getrlimit(resource.RLIMIT_NPROC)[0],
    }


def isolated(stage: str) -> None:
    request = json.load(sys.stdin)
    null = os.open(os.devnull, os.O_RDWR)
    os.dup2(null, 0)  # the code under test gets no request and no input
    report_fd = os.dup(1)
    os.dup2(2, 1)  # the code's stdout goes with its stderr, never into the report
    os.close(null)
    report: dict[str, Any] = {"nonce": request["nonce"]}
    if request.get("mode") == "probe":
        _apply_limits(request["limits"])
        report["probe"] = _probe(request["probe"])
    else:
        work = tempfile.mkdtemp(prefix=WORK_PREFIX)  # owned by this user, mode 0700
        repo = os.path.join(work, "repo")
        shutil.copytree(os.path.join(stage, "repo"), repo, symlinks=True)
        os.chdir(repo)
        _apply_limits(request["limits"])
        report.update(_run_cases(request))
    sys.stdout.flush()
    sys.stderr.flush()
    os.write(report_fd, json.dumps(report).encode("utf-8"))
    os.close(report_fd)
    os._exit(0)


def cleanup() -> None:
    """Kill every other process of this user (daemons included) and remove its work folders.
    The engine refuses a check user that is root or the engine's own user (isolation.py)."""
    for _ in range(3):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(-1, signal.SIGKILL)  # not this process itself (kill(2))
    tmp = tempfile.gettempdir()
    for name in os.listdir(tmp):
        path = os.path.join(tmp, name)
        with contextlib.suppress(OSError):
            if name.startswith(WORK_PREFIX) and os.lstat(path).st_uid == os.getuid():
                shutil.rmtree(path, ignore_errors=True)
    os._exit(0)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--isolated":
        isolated(sys.argv[2])
    elif len(sys.argv) == 2 and sys.argv[1] == "--cleanup":
        cleanup()
    else:
        main()
