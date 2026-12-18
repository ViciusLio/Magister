"""Read a Jira-like export from the inbox folder into typed tickets.

The export is untrusted data: size, count and every field are bounded, symbolic links are
refused, an unknown status or an inconsistent ticket (done without a resolution date, or the
reverse) is an error instead of a guess. Nothing in a file is ever evaluated.

Inbox layout (all names fixed):
  project.json            the project, its milestone and the reporting date (`as_of`)
  issues.json | issues.csv   exactly one of them
  previous_report.json    optional: the previous week's published `.json` (or the same fields)
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .models import KEY_RE, RAG, Category, Link, Project, Ticket

MAX_FILE_BYTES = 5_000_000
MAX_ISSUES = 5_000
MAX_CELL = 400

# Jira status names (case-insensitive) mapped to a category. An unknown status is refused: the
# metrics must not guess whether "Parked" counts as open work.
STATUS_CATEGORY: dict[str, Category] = {
    "to do": Category.TODO,
    "todo": Category.TODO,
    "open": Category.TODO,
    "backlog": Category.TODO,
    "selected for development": Category.TODO,
    "in progress": Category.IN_PROGRESS,
    "in development": Category.IN_PROGRESS,
    "in review": Category.IN_REVIEW,
    "code review": Category.IN_REVIEW,
    "in test": Category.IN_REVIEW,
    "blocked": Category.BLOCKED,
    "on hold": Category.BLOCKED,
    "done": Category.DONE,
    "closed": Category.DONE,
    "resolved": Category.DONE,
}

_CSV_COLUMNS: dict[str, tuple[str, ...]] = {
    "key": ("issue key", "key"),
    "summary": ("summary",),
    "status": ("status",),
    "assignee_role": ("assignee role", "role"),
    "created": ("created",),
    "resolved": ("resolved",),
    "due": ("due date", "due"),
    "points": ("story points", "points"),
    "links": ("linked issues", "links"),
}
_LINK_TYPES = ("is blocked by", "blocks", "relates to")


class PreviousReport(BaseModel):
    """What the next week needs from a published report: its date and its scope."""

    model_config = ConfigDict(extra="ignore", frozen=True)
    as_of: date
    scope_keys: list[str] = Field(max_length=MAX_ISSUES)
    scope_points: float = Field(ge=0)
    rag: RAG | None = None

    @field_validator("scope_keys")
    @classmethod
    def _keys(cls, keys: list[str]) -> list[str]:
        if not all(KEY_RE.match(k) for k in keys):
            raise ValueError("scope_keys must be ticket keys")
        return keys


class Export(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    project: Project
    tickets: list[Ticket]
    previous: PreviousReport | None
    sources: dict[str, str]  # file name -> sha256 of the bytes read


class ExportError(ValueError):
    """The export cannot be used; the message says where, never quoting more than a few chars."""


def _short(value: object) -> str:
    text = str(value)[:40]
    return repr("".join(ch if ch.isprintable() else "?" for ch in text))


def _read(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ExportError(f"{path.name}: not a regular file")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ExportError(f"{path.name}: larger than {MAX_FILE_BYTES} bytes")
    return path.read_bytes()


def _text(data: bytes, name: str) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ExportError(f"{name}: not UTF-8 text") from None


def parse_date(value: object, field: str) -> date | None:
    """ISO date or datetime, or Jira's `18/Nov/26 9:14 AM`; empty means no date."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str):
        raise ExportError(f"{field}: a date must be text, not {_short(value)}")
    text = value.strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", text):
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            raise ExportError(f"{field}: invalid date {_short(text)}") from None
    first = text.split(" ", 1)[0]
    try:
        return datetime.strptime(first, "%d/%b/%y").date()
    except ValueError:
        raise ExportError(f"{field}: unsupported date {_short(text)}") from None


def _points(value: object, key: str) -> float:
    if value is None or (isinstance(value, str) and not value.strip()):
        return 0.0
    try:
        number = float(str(value).replace(",", ".")) if isinstance(value, str) else float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ExportError(f"{key}: story points {_short(value)} is not a number") from None
    if not 0 <= number <= 100 or number != number:
        raise ExportError(f"{key}: story points out of range")
    return round(number, 2)


def _links(value: object, key: str) -> tuple[Link, ...]:
    raw: list[Any] = []
    if isinstance(value, str):
        for part in filter(None, (p.strip() for p in value.split(";"))):
            kind, _, target = part.rpartition(":")
            raw.append({"type": kind.strip().lower(), "key": target.strip()})
    elif isinstance(value, list):
        raw = list(value)
    elif value is not None:
        raise ExportError(f"{key}: links must be a list or text")
    out: list[Link] = []
    for item in raw[:50]:
        if not isinstance(item, dict) or item.get("type") not in _LINK_TYPES:
            raise ExportError(f"{key}: link type must be one of {', '.join(_LINK_TYPES)}")
        try:
            out.append(Link(type=item["type"], key=str(item.get("key", ""))))
        except ValidationError:
            raise ExportError(
                f"{key}: link key {_short(item.get('key'))} is not a ticket key"
            ) from None
    return tuple(out)


def _ticket(row: dict[str, Any]) -> Ticket:
    key = str(row.get("key", "")).strip()
    if not KEY_RE.match(key):
        raise ExportError(f"issue key {_short(key)} is not like PROJ-123")
    for name, value in row.items():
        if isinstance(value, str) and len(value) > MAX_CELL:
            raise ExportError(f"{key}: field '{name}' is longer than {MAX_CELL} characters")
    status = str(row.get("status", "")).strip()
    category = STATUS_CATEGORY.get(status.casefold())
    if category is None:
        raise ExportError(f"{key}: unknown status {_short(status)}; add it to STATUS_CATEGORY")
    role = str(row.get("assignee_role", "")).strip()
    if not role:
        raise ExportError(f"{key}: no assignee role (the export must carry a role, not a person)")
    created = parse_date(row.get("created"), f"{key}.created")
    if created is None:
        raise ExportError(f"{key}: no created date")
    resolved = parse_date(row.get("resolved"), f"{key}.resolved")
    if (category is Category.DONE) != (resolved is not None):
        raise ExportError(f"{key}: status {_short(status)} and the resolved date disagree")
    if resolved is not None and resolved < created:
        raise ExportError(f"{key}: resolved before it was created")
    try:
        return Ticket(
            key=key,
            summary=str(row.get("summary", "")).strip()[:200],
            status=status[:40],
            category=category,
            assignee_role=role[:40],
            created=created,
            resolved=resolved,
            due=parse_date(row.get("due"), f"{key}.due"),
            points=_points(row.get("points"), key),
            links=_links(row.get("links"), key),
        )
    except ValidationError as exc:
        raise ExportError(f"{key}: {exc.errors()[0]['msg']}") from None


def _json_rows(text: str) -> list[dict[str, Any]]:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        raise ExportError("issues.json: not valid JSON") from None
    rows = data.get("issues") if isinstance(data, dict) else data
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ExportError("issues.json: expected a list of issues (or {'issues': [...]})")
    return rows


def _csv_rows(text: str) -> list[dict[str, Any]]:
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration:
        raise ExportError("issues.csv: empty") from None
    names = [h.strip().casefold() for h in header]
    index: dict[str, int] = {}
    for field, aliases in _CSV_COLUMNS.items():
        found = [names.index(a) for a in aliases if a in names]
        if found:
            index[field] = found[0]
    missing = [f for f in ("key", "status", "assignee_role", "created") if f not in index]
    if missing:
        raise ExportError(f"issues.csv: no column for {', '.join(missing)} (see the README)")
    rows: list[dict[str, Any]] = []
    for n, record in enumerate(reader, start=2):
        if not any(c.strip() for c in record):
            continue
        if len(rows) >= MAX_ISSUES:
            raise ExportError(f"more than {MAX_ISSUES} issues")
        rows.append({f: (record[i] if i < len(record) else "") for f, i in index.items()})
        if n > MAX_ISSUES + 1:
            raise ExportError(f"more than {MAX_ISSUES} issues")
    return rows


def parse_project(text: str) -> Project:
    try:
        return Project.model_validate(json.loads(text))
    except (ValueError, RecursionError) as exc:
        raise ExportError(f"project.json: {str(exc)[:120]}") from None


def load_export(inbox: Path) -> Export:
    """Load project, issues and the optional previous report from `inbox`."""
    if inbox.is_symlink() or not inbox.is_dir():
        raise ExportError("the inbox is not a folder")
    sources: dict[str, str] = {}

    def read(name: str) -> str:
        data = _read(inbox / name)
        sources[name] = hashlib.sha256(data).hexdigest()
        return _text(data, name)

    project = parse_project(read("project.json"))
    have = [n for n in ("issues.json", "issues.csv") if (inbox / n).exists()]
    if len(have) != 1:
        raise ExportError("the inbox needs exactly one of issues.json and issues.csv")
    text = read(have[0])
    rows = _json_rows(text) if have[0].endswith(".json") else _csv_rows(text)
    if not rows or len(rows) > MAX_ISSUES:
        raise ExportError(f"the export must hold 1 to {MAX_ISSUES} issues")
    tickets = [_ticket(r) for r in rows]
    keys = [t.key for t in tickets]
    if len(set(keys)) != len(keys):
        raise ExportError("duplicate issue keys in the export")
    known = set(keys)
    for t in tickets:
        for link in t.links:
            if link.key not in known:
                raise ExportError(f"{t.key}: links to {link.key}, which is not in the export")
        if t.created > project.as_of:
            raise ExportError(f"{t.key}: created after the reporting date {project.as_of}")
        if t.resolved is not None and t.resolved > project.as_of:
            raise ExportError(f"{t.key}: resolved after the reporting date {project.as_of}")
    previous: PreviousReport | None = None
    if (inbox / "previous_report.json").exists():
        try:
            previous = PreviousReport.model_validate_json(read("previous_report.json"))
        except ValidationError as exc:
            raise ExportError(f"previous_report.json: {exc.errors()[0]['msg']}") from None
        if previous.as_of >= project.as_of:
            raise ExportError("previous_report.json is not older than the reporting date")
    return Export(project=project, tickets=tickets, previous=previous, sources=sources)
