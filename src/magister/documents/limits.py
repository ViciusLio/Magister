"""Run input limits a line declares (ADR 0026, decisions 1 and 2), and the engine-side check.

No optional dependency here: `magister.line` imports this module."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..errors import MagisterError

MiB = 1024 * 1024
KiB = 1024

# The defaults of ADR 0026 decision 1 (Fable review, accepted 2026-12-18). A line may set a
# smaller value, never a larger one: each default is also the field's maximum.
DEFAULT_MAX_INPUT_BYTES = 5 * MiB
DEFAULT_MAX_FILES = 3
DEFAULT_MAX_PDF_PAGES = 50
DEFAULT_MAX_SHEETS = 10
DEFAULT_MAX_CELLS = 50_000
DEFAULT_MAX_EXTRACTED_BYTES = 200 * KiB

Format = Literal["txt", "md", "csv", "xlsx", "docx", "pdf"]
TEXT_FORMATS: tuple[Format, ...] = ("txt", "md", "csv")
BINARY_FORMATS: tuple[Format, ...] = ("xlsx", "docx", "pdf")
FORMATS: tuple[Format, ...] = TEXT_FORMATS + BINARY_FORMATS

# The key under which a run's extracted inputs sit in its initial data.
INITIAL_KEY = "run_inputs"
MANIFEST_FIELDS = (
    "name",
    "size",
    "media_type",
    "format",
    "raw_sha256",
    "text_sha256",
    "extractor",
    "extractor_version",
    "supplied_by",
)
OPTIONAL_MANIFEST_FIELDS = ("pages", "sheets", "cells", "flags")


class InputRefused(MagisterError):
    """An input outside the line's limits or formats. Refused, never truncated."""


class RunInputs(BaseModel):
    """The optional `run_inputs:` block of a line (ADR 0026)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_input_bytes: int = Field(default=DEFAULT_MAX_INPUT_BYTES, ge=1, le=DEFAULT_MAX_INPUT_BYTES)
    min_files: int = Field(default=1, ge=0, le=DEFAULT_MAX_FILES)
    max_files: int = Field(default=DEFAULT_MAX_FILES, ge=1, le=DEFAULT_MAX_FILES)
    max_pdf_pages: int = Field(default=DEFAULT_MAX_PDF_PAGES, ge=1, le=DEFAULT_MAX_PDF_PAGES)
    max_sheets: int = Field(default=DEFAULT_MAX_SHEETS, ge=1, le=DEFAULT_MAX_SHEETS)
    max_cells: int = Field(default=DEFAULT_MAX_CELLS, ge=1, le=DEFAULT_MAX_CELLS)
    # The total over all the run's files (not per file), so the worst case does not depend on
    # how the text is split.
    max_extracted_bytes: int = Field(
        default=DEFAULT_MAX_EXTRACTED_BYTES, ge=1, le=DEFAULT_MAX_EXTRACTED_BYTES
    )
    formats: tuple[Format, ...] = Field(default=FORMATS, min_length=1)
    # Hidden sheets, rows and columns, hidden docx text, comments, tracked deletions, alt text:
    # always flagged, extracted only with `include`.
    hidden_content: Literal["exclude", "include"] = "exclude"
    # The tool station whose artifacts carry the document at a gate (decision 7).
    intake_station: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]*$")

    def check_counts(self, files: int) -> None:
        if files < self.min_files:
            raise InputRefused(f"this line needs at least {self.min_files} file(s)")
        if files > self.max_files:
            raise InputRefused(f"this line accepts at most {self.max_files} file(s) per run")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


MAX_NAME_CHARS = 120
# What `clean_name` can produce: no controls, path separators or lone surrogates.
_NAME_BAD = re.compile("[\x00-\x1f\x7f/\\\\" + chr(0xD800) + "-" + chr(0xDFFF) + "]")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SHORT = re.compile(r"^[\x20-\x7e]{1,80}$")  # printable ASCII: media type, extractor, ids
_FLAG = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def _check_manifest_types(item: Mapping[str, Any]) -> None:
    """Every manifest field has the type and shape the extractor writes (security review,
    item 7): the engine does not trust the host to have called `extract`."""

    def bad(field: str) -> InputRefused:
        return InputRefused(f"an input manifest has an invalid {field}")

    name = item["name"]
    if not isinstance(name, str) or not 0 < len(name) <= MAX_NAME_CHARS or _NAME_BAD.search(name):
        raise bad("name")
    for field in ("raw_sha256", "text_sha256"):
        if not isinstance(item[field], str) or not _HEX64.match(item[field]):
            raise bad(field)
    for field in ("media_type", "extractor", "extractor_version", "supplied_by"):
        if not isinstance(item[field], str) or not _SHORT.match(item[field]):
            raise bad(field)
    if item["format"] not in FORMATS:
        raise bad("format")
    for field in ("size", "pages", "sheets", "cells"):
        value = item.get(field, 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise bad(field)
    flags = item.get("flags", [])
    if not isinstance(flags, list) or len(flags) > 40:
        raise bad("flags")
    if not all(isinstance(f, str) and _FLAG.match(f) for f in flags):
        raise bad("flags")


def check_run_inputs(
    limits: RunInputs | None, inputs: Sequence[Mapping[str, Any]], starter_id: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The engine's own check of the inputs given to `Engine.start` (it does not trust the
    host): the line declares inputs, counts and sizes are within its limits, each text has the
    hash its manifest says, and the starter supplied them. Returns the entries for the initial
    data (manifest and text) and the manifests for `run.started` (no text)."""
    if limits is None:
        raise InputRefused("this line declares no run_inputs: it takes no uploaded files")
    limits.check_counts(len(inputs))
    entries: list[dict[str, Any]] = []
    manifests: list[dict[str, Any]] = []
    total = 0
    for item in inputs:
        text = item.get("text")
        if not isinstance(text, str):
            raise InputRefused("an input has no extracted text")
        missing = [k for k in MANIFEST_FIELDS if k not in item]
        unknown = sorted(
            set(item) - set(MANIFEST_FIELDS) - set(OPTIONAL_MANIFEST_FIELDS) - {"text"}
        )
        if missing or unknown:
            raise InputRefused(f"an input manifest is malformed: {missing or unknown}")
        _check_manifest_types(item)
        if item["format"] not in limits.formats:
            raise InputRefused(f"format '{item['format']}' is not accepted by this line")
        size = item["size"]
        if not isinstance(size, int) or size < 0 or size > limits.max_input_bytes:
            raise InputRefused(f"'{item['name']}' is larger than {limits.max_input_bytes} bytes")
        if sha256_text(text) != item["text_sha256"]:
            raise InputRefused(f"'{item['name']}': the text does not match its manifest")
        if item["supplied_by"] != starter_id:
            raise InputRefused("inputs are supplied by the person who starts the run")
        total += len(text.encode("utf-8"))
        manifest = {k: item[k] for k in (*MANIFEST_FIELDS, *OPTIONAL_MANIFEST_FIELDS) if k in item}
        manifests.append(manifest)
        entries.append({**manifest, "text": text})
    if total > limits.max_extracted_bytes:
        raise InputRefused(
            f"the extracted text ({total} bytes) is larger than this line's "
            f"max_extracted_bytes ({limits.max_extracted_bytes})"
        )
    return entries, manifests


def check_restored_inputs(started: Mapping[str, Any], initial: Mapping[str, Any]) -> None:
    """Restore (ADR 0026, audit): the saved initial data carries exactly the inputs
    `run.started` recorded, with their texts. Never re-extracts."""
    recorded = started.get("inputs")
    saved = initial.get(INITIAL_KEY)
    if recorded is None:
        return
    if not isinstance(saved, list) or len(saved) != len(recorded):
        raise MagisterError("the saved run inputs are not the ones the run started with")
    for manifest, entry in zip(recorded, saved, strict=True):
        if not isinstance(entry, dict) or not isinstance(entry.get("text"), str):
            raise MagisterError("a saved run input has no text")
        if {k: v for k, v in entry.items() if k != "text"} != manifest:
            raise MagisterError("a saved run input's manifest differs from run.started")
        if sha256_text(entry["text"]) != manifest.get("text_sha256"):
            raise MagisterError("a saved run input's text no longer matches its hash")
