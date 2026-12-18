"""Office Open XML (xlsx, docx): our own zip pre-scan, and the docx reader (ADR 0026, decision 2).

Runs only inside the isolated extraction process (`magister.documents.worker`). Needs the
`documents` extra (`defusedxml`)."""

from __future__ import annotations

import io
import posixpath
import zipfile
from collections.abc import Iterator
from typing import Any

from defusedxml import ElementTree as SafeET

from .limits import InputRefused, RunInputs

MiB = 1024 * 1024
MAX_ENTRIES = 5_000
MAX_ENTRY_BYTES = 64 * MiB  # one uncompressed part
MAX_TOTAL_BYTES = 128 * MiB  # all parts together, uncompressed
MAX_RATIO = 100  # uncompressed / compressed, for parts above RATIO_FLOOR
RATIO_FLOOR = 1 * MiB
MAX_XML_PART_BYTES = 8 * MiB  # a part we parse ourselves (about 17x in memory once parsed)

CT_NS = "{http://schemas.openxmlformats.org/package/2006/content-types}"
MAIN_TYPES = {
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml": "xlsx",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml": "docx",
}


def _parse_xml(data: bytes, what: str) -> Any:
    """defusedxml with DTDs forbidden: no external entities, no entity expansion."""
    try:
        return SafeET.fromstring(data, forbid_dtd=True)
    except Exception as exc:  # defusedxml's DTDForbidden, EntitiesForbidden, ParseError, ...
        name = type(exc).__name__
        if "Forbidden" in name:
            raise InputRefused(f"{what}: XML with a DTD or entities is refused (XXE)") from None
        raise InputRefused(f"{what}: the XML is not well formed") from None


def _read(zf: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    if info.file_size > limit:
        raise InputRefused(f"part '{info.filename}' is too large")
    # zipfile never returns more than the declared size, and checks the CRC at the end.
    with zf.open(info) as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise InputRefused(f"part '{info.filename}' is too large")
    return data


# A DTD in any encoding an XML parser accepts: UTF-8, UTF-16 and UTF-32, either byte order.
_DTD_MARKERS = tuple(
    word.encode(codec)
    for word in ("<!DOCTYPE", "<!ENTITY")
    for codec in ("utf-8", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be")
)
_DTD_TAIL = max(len(m) for m in _DTD_MARKERS)


def _has_dtd(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> bool:
    """Stream the part looking for a DTD, without holding it whole."""
    tail = b""
    with zf.open(info) as handle:
        while True:
            chunk = handle.read(256 * 1024)
            if not chunk:
                return False
            window = tail + chunk
            if any(marker in window for marker in _DTD_MARKERS):
                return True
            tail = window[-_DTD_TAIL:]


def prescan(raw: bytes, expected: str, flags: set[str]) -> zipfile.ZipFile:
    """Check the container before anything is decompressed (from the central directory),
    then the content types and every XML part for a DTD. Returns the open archive."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
        infos = zf.infolist()
    except (zipfile.BadZipFile, ValueError, OSError):
        raise InputRefused(f"the file is not a valid {expected} (not a zip archive)") from None
    if len(infos) > MAX_ENTRIES:
        raise InputRefused(f"the archive has more than {MAX_ENTRIES} parts")
    # Two parts with one name: which one a reader takes is up to the library, so what we
    # check could differ from what is read (security review, item 6). Zip names are
    # case-sensitive, but OOXML part names are not (ECMA-376 part 2).
    if len({i.filename.lower() for i in infos}) != len(infos):
        raise InputRefused("the archive has two parts with the same name")
    total = 0
    for info in infos:
        name = info.filename
        parts = name.split("/")
        if name.startswith("/") or "\\" in name or ".." in parts or ":" in parts[0]:
            raise InputRefused("the archive has a part with an unsafe path")
        if info.flag_bits & 0x1:
            raise InputRefused("encrypted archives are refused")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise InputRefused("the archive uses an unsupported compression method")
        if info.file_size > MAX_ENTRY_BYTES:
            raise InputRefused(f"part '{name}' is larger than {MAX_ENTRY_BYTES} bytes uncompressed")
        if info.file_size > RATIO_FLOOR and info.file_size > MAX_RATIO * max(info.compress_size, 1):
            raise InputRefused(f"part '{name}' is compressed suspiciously well (a zip bomb?)")
        total += info.file_size
        if total > MAX_TOTAL_BYTES:
            raise InputRefused(f"the archive is larger than {MAX_TOTAL_BYTES} bytes uncompressed")
        if posixpath.basename(name).lower() == "vbaproject.bin":
            raise InputRefused("the file contains macros (vbaProject.bin): refused")
        if "/embeddings/" in name.lower():
            flags.add("embedded_objects")  # never opened
    names = {i.filename: i for i in infos}
    ct = names.get("[Content_Types].xml")
    if ct is None:
        raise InputRefused(f"the file is not a valid {expected} (no [Content_Types].xml)")
    root = _parse_xml(_read(zf, ct, MiB), "[Content_Types].xml")
    kinds = set()
    for node in root:
        ctype = str(node.get("ContentType", ""))
        if "macroenabled" in ctype.lower() or "vbaproject" in ctype.lower():
            raise InputRefused("the file is macro-enabled (xlsm, docm): refused")
        if node.tag == f"{CT_NS}Override" and ctype in MAIN_TYPES:
            kinds.add(MAIN_TYPES[ctype])
    if kinds != {expected}:
        found = ", ".join(sorted(kinds)) or "neither xlsx nor docx"
        raise InputRefused(f"the content is not {expected} (its content types say: {found})")
    for info in infos:
        lower = info.filename.lower()
        if (lower.endswith((".xml", ".rels", ".vml"))) and _has_dtd(zf, info):
            raise InputRefused(f"part '{info.filename}' declares a DTD or entities (XXE): refused")
    return zf


# ------------------------------------------------------------------------------------ docx
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"


MAX_TABLE_NESTING = 8  # tables inside table cells (security review B-1)
MAX_DOCX_DEPTH = 200  # elements inside elements, well under Python's recursion limit


class _Docx:
    def __init__(self, include_hidden: bool, flags: set[str], budget: int) -> None:
        self.include_hidden = include_hidden
        self.flags = flags
        self.budget = budget
        self.size = 0

    def _count(self, text: str) -> str:
        self.size += len(text.encode("utf-8"))
        if self.size > self.budget:
            raise InputRefused(f"the extracted text is larger than {self.budget} bytes")
        return text

    def _hidden(self, kind: str) -> bool:
        """Flag hidden content; True if it is to be skipped."""
        self.flags.add(kind)
        return not self.include_hidden

    def paragraphs(self, root: Any) -> Iterator[str]:
        """Every paragraph, in order; a text box's paragraphs come after the paragraph that
        anchors it; a table row is one line with its cells separated by ` | `. Each paragraph
        is counted against the budget once, when it is built, so nesting cannot multiply it."""
        yield from self._block(root, 0, 0)

    def _block(self, node: Any, depth: int, tables: int) -> Iterator[str]:
        if depth > MAX_DOCX_DEPTH:
            raise InputRefused(f"the document nests elements more than {MAX_DOCX_DEPTH} deep")
        for child in node:
            if child.tag == f"{W}p":
                yield from self._paragraph(child, depth + 1, tables)
            elif child.tag == f"{W}tbl":
                if tables >= MAX_TABLE_NESTING:
                    raise InputRefused(
                        f"the document nests tables more than {MAX_TABLE_NESTING} levels deep"
                    )
                # Direct rows only: a nested table's rows are read once, inside their cell.
                for row in child.findall(f"{W}tr"):
                    cells = []
                    for cell in row.findall(f"{W}tc"):
                        inner = self._block(cell, depth + 2, tables + 1)
                        cells.append(" ".join(p for p in inner if p))
                    if any(cells):
                        yield " | ".join(cells)
            else:
                yield from self._block(child, depth + 1, tables)

    def _paragraph(self, p: Any, depth: int, tables: int) -> Iterator[str]:
        parts: list[str] = []
        nested: list[Any] = []
        self._runs(p, parts, nested, depth)
        text = "".join(parts).strip()
        if text:
            yield self._count(text)
        for box in nested:
            yield from self._block(box, depth + 1, tables)

    def _runs(self, node: Any, parts: list[str], nested: list[Any], depth: int) -> None:
        if depth > MAX_DOCX_DEPTH:
            raise InputRefused(f"the document nests elements more than {MAX_DOCX_DEPTH} deep")
        for child in node:
            tag = child.tag
            if tag == f"{W}txbxContent":
                nested.append(child)
                continue
            if tag == f"{W}del":
                if self._hidden("tracked_changes"):
                    continue
            elif tag == f"{W}ins":
                self.flags.add("tracked_changes")
            elif tag == f"{W}r":
                props = child.find(f"{W}rPr")
                vanish = props is not None and props.find(f"{W}vanish") is not None
                if vanish and self._hidden("hidden_text"):
                    continue
            elif tag == f"{WP}docPr":
                descr = (child.get("descr") or child.get("title") or "").strip()
                if descr and not self._hidden("alt_text"):
                    parts.append(f" [image: {descr}] ")
                continue
            elif tag in (f"{W}t", f"{W}delText"):
                parts.append(child.text or "")
                continue
            elif tag == f"{W}tab":
                parts.append("\t")
                continue
            elif tag in (f"{W}br", f"{W}cr"):
                parts.append("\n")
                continue
            self._runs(child, parts, nested, depth + 1)


def docx_text(
    raw: bytes, limits: RunInputs, flags: set[str], budget: int
) -> tuple[str, dict[str, int]]:
    zf = prescan(raw, "docx", flags)
    reader = _Docx(limits.hidden_content == "include", flags, budget)
    infos = {i.filename: i for i in zf.infolist()}
    if "word/document.xml" not in infos:
        raise InputRefused("the docx has no word/document.xml")

    def part(name: str) -> Any:
        return _parse_xml(_read(zf, infos[name], MAX_XML_PART_BYTES), name)

    sections: list[str] = []
    body = list(reader.paragraphs(part("word/document.xml")))
    sections.append("\n".join(body))
    extra = sorted(
        n
        for n in infos
        if n.startswith("word/")
        and n.count("/") == 1
        and n.endswith(".xml")
        and posixpath.basename(n).startswith(("header", "footer"))
    )
    for name in extra + [n for n in ("word/footnotes.xml", "word/endnotes.xml") if n in infos]:
        root = part(name)
        if name.endswith(("footnotes.xml", "endnotes.xml")):
            notes = [
                n for n in root if n.get(f"{W}type") not in ("separator", "continuationSeparator")
            ]
            lines = [t for note in notes for t in reader.paragraphs(note)]
        else:
            lines = list(reader.paragraphs(root))
        if lines:
            label = posixpath.basename(name)[: -len(".xml")]
            sections.append(f"## {label}\n" + "\n".join(lines))
    if "word/comments.xml" in infos:
        root = part("word/comments.xml")
        if len(root):
            flags.add("comments")
            if limits.hidden_content == "include":
                lines = [t for c in root for t in reader.paragraphs(c)]
                sections.append("## comments\n" + "\n".join(lines))
    text = "\n\n".join(s for s in sections if s)
    return text, {}
