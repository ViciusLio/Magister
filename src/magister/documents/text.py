"""Text normalisation shared by every format (ADR 0026, decision 2). Standard library only."""

from __future__ import annotations

import re

from .limits import InputRefused

# Bidirectional controls, zero-width characters and Unicode tag characters: invisible on a
# page, and a classic way to hide an instruction. They are replaced by a visible marker
# (`[U+202E]`), so the person at the gate and the model both see that something was there.
_INVISIBLE_RANGES = (
    (0x061C, 0x061C),  # Arabic letter mark
    (0x200B, 0x200F),  # zero-width space, joiners, LRM, RLM
    (0x202A, 0x202E),  # bidi embeddings and overrides
    (0x2060, 0x2064),  # word joiner, invisible operators
    (0x2066, 0x2069),  # bidi isolates
    (0xFEFF, 0xFEFF),  # zero-width no-break space (a BOM inside the text)
    (0xE0000, 0xE007F),  # Unicode tag characters
)
_INVISIBLE = re.compile(
    "[" + "".join(f"{re.escape(chr(a))}-{re.escape(chr(b))}" for a, b in _INVISIBLE_RANGES) + "]"
)
BOM = chr(0xFEFF)
REPLACEMENT = chr(0xFFFD)
# C0 controls except tab and line feed (carriage returns are normalised away first), DEL, and
# lone surrogates (a pdf can yield them; they cannot be encoded as UTF-8 or counted).
_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f" + chr(0xD800) + "-" + chr(0xDFFF) + "]")


def _mark(match: re.Match[str]) -> str:
    return f"[U+{ord(match.group(0)):04X}]"


def mark_invisible(text: str) -> str:
    """Invisible and bidi characters replaced by a visible `[U+XXXX]` marker."""
    return _INVISIBLE.sub(_mark, text)


def normalise(text: str, flags: set[str], *, strict_controls: bool) -> str:
    """Line endings to LF, invisible characters made visible and flagged. Control characters
    are refused in a text file (`strict_controls`) and, in text extracted from a binary
    format, replaced by U+FFFD and flagged (a stray form feed in a pdf is not an attack)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if _CONTROL.search(text):
        if strict_controls:
            raise InputRefused("the text contains control characters (NUL or other C0 codes)")
        text = _CONTROL.sub(REPLACEMENT, text)
        flags.add("control_characters")
    if _INVISIBLE.search(text):
        flags.add("invisible_characters")
        text = _INVISIBLE.sub(_mark, text)
    return text


def decode_text_file(raw: bytes, flags: set[str]) -> str:
    """A text, Markdown or CSV file: strict UTF-8, one leading BOM removed."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InputRefused(
            f"the file is not valid UTF-8 (byte {exc.start}); save it as UTF-8 and try again"
        ) from None
    if text.startswith(BOM):
        text = text[1:]
    return normalise(text, flags, strict_controls=True)
