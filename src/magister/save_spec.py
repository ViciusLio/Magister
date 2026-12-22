"""The `save:` block of a line, its load-time rules and its fixed renderer (ADR 0031).

A `builtin.save` station writes one approved artifact through a connector the host configured.
This module holds what `magister.line` needs when a line loads, and the renderer `md/1`: a pure
function from an artifact to the bytes a person approves. No dependency on the engine.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .audit import canonical_json
from .prompt_spec import DOCUMENT_READER, SAVE

RENDERER: Literal["md/1"] = "md/1"
CONNECTOR_NAME = r"^[a-z][a-z0-9_]{0,39}$"
FILE_PREFIX = r"^[a-z][a-z0-9-]{0,39}$"
AI_SENTENCE = "Prepared with AI assistance and approved by a person."
_FIELD = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")


class SaveDef(BaseModel):
    """What to save and through which connector. No path, host, credential or limit: those
    keys do not exist, only the host's configuration has them."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    to: str = Field(pattern=CONNECTOR_NAME)
    artifact: str = Field(min_length=1, max_length=80)
    # The file name's prefix, a literal. Default: the line's name with hyphens.
    name: str | None = Field(default=None, pattern=FILE_PREFIX)
    # The order of the fields; it must name every one. Default: alphabetical.
    fields: tuple[str, ...] | None = Field(default=None, min_length=1, max_length=200)
    # Written into the block, so it is in the fingerprint: another layout is another line.
    format: Literal["markdown"] = "markdown"
    renderer: Literal["md/1"] = RENDERER

    @field_validator("fields")
    @classmethod
    def _fields(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        for name in value or ():
            if not _FIELD.fullmatch(name):
                raise ValueError(
                    f"field '{name[:80]}': 1 to 64 letters, digits and _, a letter first"
                )
        if value is not None and len(set(value)) != len(value):
            raise ValueError("a field is named twice")
        return value


# ----------------------------------------------------------------------------- load checks
def check_save_station(station: Any) -> None:
    """The block and the handler appear together, on an external tool; ValueError if not."""
    sid = station.id
    if station.save is None:
        if station.handler == SAVE:
            raise ValueError(f"station '{sid}': {SAVE} needs a save block")
        return
    if station.handler != SAVE:
        raise ValueError(f"station '{sid}': a save block needs handler {SAVE}")
    if station.kind.value != "tool" or station.side_effect.value != "external":
        raise ValueError(f"station '{sid}': {SAVE} is a tool with side_effect external")
    if len(station.inputs) != 1:
        raise ValueError(f"station '{sid}': {SAVE} saves exactly one input station")


def check_save_line(line: Any) -> None:
    """ADR 0031, decision 3: a gate always comes before a connector write, with or without AI
    in the path, and nothing comes after it. ValueError if the line breaks a rule."""
    saves = [s for s in line.stations if s.save is not None]
    if not saves:
        return
    st = saves[0]
    if len(saves) > 1:
        raise ValueError(f"station '{saves[1].id}': a line has at most one {SAVE} station")
    if line.stations[-1].id != st.id:
        raise ValueError(
            f"station '{st.id}': {SAVE} must be the last station: a later rejection could not "
            "take back what is already saved"
        )
    if not line.separation_of_duties:
        raise ValueError(f"station '{st.id}': {SAVE} needs separation_of_duties: true")
    source = line.station(st.inputs[0])
    if line.reviewing_gate(source.id) is None:  # an existing rule puts that gate before readers
        raise ValueError(
            f"station '{st.id}' saves '{source.id}', which no earlier gate reviews: a person must "
            "approve what a connector writes, with or without AI"
        )
    if source.orchestrates is not None:
        raise ValueError(
            f"station '{st.id}': cannot save the bundle of master '{source.id}': it names other "
            "artifacts, so the file would not show their content"
        )
    file_prefix(line, st)
    _check_shape(st, source)


def _check_shape(st: Any, source: Any) -> None:
    """When the source's schema is known at load, the shape is checked at load."""
    if source.handler == DOCUMENT_READER:
        raise ValueError(f"station '{st.id}': a document's text and manifest are not a flat object")
    if source.prompt is None:
        return  # a Python handler: checked at the gate
    if st.save.artifact != source.prompt.output:
        raise ValueError(
            f"station '{st.id}': '{source.id}' releases '{source.prompt.output}', "
            f"not '{st.save.artifact}'"
        )
    schema = source.prompt.output_schema
    for name, sub in schema["properties"].items():
        inner = sub["items"] if sub["type"] == "array" else sub
        if inner["type"] in ("array", "object"):
            raise ValueError(
                f"station '{st.id}': field '{name}' of '{source.id}' is nested: {RENDERER} saves a "
                "flat object of texts, numbers, booleans and lists of those"
            )
        if not _FIELD.fullmatch(name):
            raise ValueError(f"station '{st.id}': field '{name}' must start with a letter")
    if st.save.fields is not None:
        missing = sorted(set(schema["properties"]) - set(st.save.fields))
        unknown = sorted(set(st.save.fields) - set(schema["properties"]))
        if missing or unknown:
            what = f"leaves out '{missing[0]}'" if missing else f"names unknown '{unknown[0]}'"
            raise ValueError(
                f"station '{st.id}': fields {what}: it must name every field of '{source.id}'"
            )


def file_prefix(line: Any, station: Any) -> str:
    name: str = station.save.name or str(line.name).replace("_", "-")
    if not re.fullmatch(FILE_PREFIX, name) or name.endswith("\n"):
        raise ValueError(
            f"station '{station.id}': give save.name (a-z, 0-9 and -): the line's name cannot "
            "start a file name"
        )
    return name


def field_rules(line: Any, station: Any) -> tuple[tuple[str, ...] | None, tuple[str, ...]]:
    """The order of the fields (None: the artifact's own, sorted) and the required ones."""
    source = line.station(station.inputs[0])
    schema = source.prompt.output_schema if source.prompt is not None else None
    order = station.save.fields
    if order is None and schema is not None:
        order = tuple(sorted(schema["properties"]))
    return order, tuple(schema["required"]) if schema is not None else ()


def made_with_ai(line: Any, station: Any) -> bool:
    """An AI station is behind what the station saves."""
    return any(line.counts_as_ai(sid) for sid in line._ancestors(station.id))


# ------------------------------------------------------------------------------ the renderer
class UnsupportedShape(ValueError):
    """The artifact is not a flat object `md/1` can write. Never quotes the content."""


# Characters a screen may hide, reorder or treat as a line break, written visibly instead. The
# ranges are fixed here, not read from the platform's Unicode tables, so the same artifact gives
# the same bytes on every Python version. A change to this table is a new renderer version.
_INVISIBLE = (
    (0x00, 0x08), (0x0B, 0x1F), (0x7F, 0x9F),  # C0 (not tab and LF), DEL and C1 controls
    (0xAD, 0xAD), (0x34F, 0x34F), (0x61C, 0x61C),  # soft hyphen, grapheme joiner, Arabic mark
    (0x115F, 0x1160), (0x3164, 0x3164), (0xFFA0, 0xFFA0),  # Hangul fillers
    (0x17B4, 0x17B5), (0x180B, 0x180F),  # Khmer inherent vowels, Mongolian selectors
    (0x200B, 0x200F), (0x2028, 0x202E), (0x2060, 0x206F),  # zero width, breaks, bidi
    (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xFFF0, 0xFFFB),  # variation selectors, BOM, specials
    (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A),  # shorthand and musical format controls
    (0xE0000, 0xE0FFF),  # tag characters and variation selectors supplement
)  # fmt: skip
_HIDDEN = re.compile("[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in _INVISIBLE) + "]")
_PUNCTUATION = re.compile(r"[\\`*_{}\[\]()#+\-.!|<>&~=$]")


def _escape(text: str) -> str:
    return _PUNCTUATION.sub(lambda m: "\\" + m.group(), text)


def _paragraphs(value: Any) -> list[str]:
    """A scalar as Markdown paragraphs: lines trimmed and joined by hard breaks."""
    if isinstance(value, bool):
        return ["true" if value else "false"]
    if isinstance(value, (int, float)):
        try:
            return [_escape(canonical_json(value).decode("ascii"))]
        except ValueError:
            raise UnsupportedShape("a number is not finite") from None
    if not isinstance(value, str):
        raise UnsupportedShape("a value is not text, a number, a boolean or a list of those")
    if any(0xD800 <= ord(ch) <= 0xDFFF for ch in value):
        raise UnsupportedShape("a text has a lone surrogate")
    text = _HIDDEN.sub(lambda m: f"[U+{ord(m.group()):04X}]", value.replace("\r\n", "\n"))
    blocks: list[list[str]] = [[]]
    for raw in text.split("\n"):
        line = _escape(raw.strip(" \t"))
        if line:
            blocks[-1].append(line)
        elif blocks[-1]:
            blocks.append([])
    found = ["\\\n".join(block) for block in blocks if block]
    return found or ["\\(empty\\)"]


def _item(value: Any) -> str:
    if isinstance(value, (list, dict)):
        raise UnsupportedShape("a list holds a list or an object")
    return "- " + "\n\n".join(_paragraphs(value)).replace("\n", "\n  ").replace("\n  \n", "\n\n")


def render_markdown(
    payload: Any,
    *,
    fields: Sequence[str] | None = None,
    required: Sequence[str] = (),
    ai: bool = False,
) -> bytes:
    """The exact bytes of the file: UTF-8, LF, no BOM. A heading per field, a paragraph for a
    value, a list for a list. `fields` must name every field present; one it names that is
    absent is written as not given, unless `required`. UnsupportedShape for anything else."""
    if not isinstance(payload, Mapping) or not payload:
        raise UnsupportedShape("not an object with fields")
    order = list(fields) if fields is not None else sorted(payload)
    if any(not isinstance(k, str) or not _FIELD.fullmatch(k) for k in [*payload, *order]):
        raise UnsupportedShape("a field name is not plain letters, digits and _")
    if not set(payload) <= set(order) or not set(required) <= set(payload):
        raise UnsupportedShape("the fields are not the ones the line saves")
    blocks: list[str] = []
    for name in order:
        blocks.append("## " + name.replace("_", " ").rstrip(" "))
        if name not in payload:
            blocks.append("\\(not given\\)")
        elif isinstance(payload[name], list):
            blocks.append("\n".join(_item(v) for v in payload[name]) or "\\(empty\\)")
        else:
            blocks.extend(_paragraphs(payload[name]))
    if ai:
        blocks += ["---", AI_SENTENCE]
    return ("\n\n".join(blocks) + "\n").encode("utf-8")


def file_name(prefix: str, content_sha256: str) -> str:
    """No text from a document or a model can reach a path."""
    return f"{prefix}-{content_sha256[:16]}.md"
