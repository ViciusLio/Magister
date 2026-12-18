"""The isolated extraction process (ADR 0026, decision 2: isolation is mandatory).

Started by `magister.documents.extract` as `python -s -m magister.documents.worker`, killed
when its timeout expires. Reads one request from stdin (a JSON header line, then the raw
bytes) and writes one JSON answer to stdout. On Linux it also caps its own memory."""

from __future__ import annotations

import json
import sys
from importlib import metadata
from typing import Any

MEMORY_LIMIT_BYTES = 1024 * 1024 * 1024  # 1 GiB of address space, Linux only
LIBRARIES = {"xlsx": "openpyxl", "docx": "defusedxml", "pdf": "pypdf"}


def _limit_memory() -> None:
    if sys.platform.startswith("linux"):
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT_BYTES, MEMORY_LIMIT_BYTES))


def run(header: dict[str, Any], raw: bytes) -> dict[str, Any]:
    from .limits import InputRefused, RunInputs

    limits = RunInputs.model_validate(header["limits"])
    budget = int(header["budget"])
    fmt = header["format"]
    flags: set[str] = set()
    try:
        if fmt == "xlsx":
            from .xlsx import xlsx_text as reader
        elif fmt == "docx":
            from .ooxml import docx_text as reader
        elif fmt == "pdf":
            from .pdf import pdf_text as reader
        else:
            return {"ok": False, "error": f"no isolated reader for '{fmt}'"}
        text, counts = reader(raw, limits, flags, budget)
    except InputRefused as exc:
        return {"ok": False, "error": str(exc)}
    except MemoryError:
        return {"ok": False, "error": "the file needs too much memory to read"}
    library = LIBRARIES[fmt]
    return {
        "ok": True,
        "text": text,
        "counts": counts,
        "flags": sorted(flags),
        "library": f"{library} {metadata.version(library)}",
    }


def main() -> None:
    _limit_memory()
    stdin = sys.stdin.buffer
    header = json.loads(stdin.readline())
    raw = stdin.read()
    try:
        answer = run(header, raw)
    except Exception as exc:  # never a traceback with document content on stdout
        answer = {"ok": False, "error": f"the file cannot be read ({type(exc).__name__})"}
    sys.stdout.write(json.dumps(answer))
    sys.stdout.flush()


if __name__ == "__main__":
    main()
