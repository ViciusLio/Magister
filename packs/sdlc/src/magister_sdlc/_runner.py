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
"""

import importlib
import json
import os
import resource
import sys
from decimal import Decimal

_VALUE_CHARS = 200


def _limit(which: int, value: int) -> None:
    _soft, hard = resource.getrlimit(which)
    if hard != resource.RLIM_INFINITY:
        value = min(value, hard)
    resource.setrlimit(which, (value, value))


def _text(value: object) -> str:
    try:
        text = str(value)
    except Exception as exc:  # any failure of untrusted __str__ is a result
        text = f"<str() raised {type(exc).__name__}>"
    return text[:_VALUE_CHARS]


def main() -> None:
    request_path, result_path = sys.argv[1], sys.argv[2]
    with open(request_path, encoding="utf-8") as fh:
        request = json.load(fh)
    out = open(result_path, "w", encoding="utf-8")  # noqa: SIM115 - kept open past the limits
    lim = request["limits"]
    _limit(resource.RLIMIT_CORE, 0)
    _limit(resource.RLIMIT_CPU, int(lim["cpu_s"]))
    _limit(resource.RLIMIT_AS, int(lim["address_space_bytes"]))
    _limit(resource.RLIMIT_FSIZE, int(lim["file_size_bytes"]))
    _limit(resource.RLIMIT_NOFILE, int(lim["open_files"]))
    _limit(resource.RLIMIT_NPROC, int(lim["processes"]))

    convert = {"str": str, "int": int, "decimal": Decimal}[request["argument"]]
    report: dict[str, object] = {"nonce": request["nonce"], "results": []}
    sys.path.append(os.getcwd())
    try:
        module = importlib.import_module(request["module"])
        function = getattr(module, request["function"])
    except BaseException as exc:  # SystemExit at import is a failure too
        report["import_error"] = f"{type(exc).__name__}: {_text(exc)}"
    else:
        results: list[dict[str, object]] = []
        for i, given in enumerate(request["inputs"]):
            try:
                results.append({"i": i, "value": _text(function(convert(given)))})
            except BaseException as exc:  # recorded per case
                results.append({"i": i, "error": f"{type(exc).__name__}: {_text(exc)}"})
        report["results"] = results
    sys.stdout.flush()
    sys.stderr.flush()
    out.write(json.dumps(report))
    out.close()
    os._exit(0)  # no atexit hooks of the code under test after the report is written


if __name__ == "__main__":
    main()
