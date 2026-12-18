"""Small files built in memory for the run input tests (ADR 0026): benign and malicious."""

from __future__ import annotations

import io
import zipfile

CT = "http://schemas.openxmlformats.org/package/2006/content-types"
DOCX_MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
DOCM_MAIN = "application/vnd.ms-word.document.macroEnabled.main+xml"
XLSM_MAIN = "application/vnd.ms-excel.sheet.macroEnabled.main+xml"
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def content_types(main_part: str, main_type: str) -> str:
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><Types xmlns="{CT}">'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="{main_part}" ContentType="{main_type}"/></Types>'
    )


def docx(
    body: str,
    *,
    main_type: str = DOCX_MAIN,
    extra: dict[str, str | bytes] | None = None,
    document_prefix: str = "",
) -> bytes:
    """A minimal docx whose body is `body` (WordprocessingML inside <w:body>)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types("/word/document.xml", main_type))
        zf.writestr(
            "word/document.xml",
            f'<?xml version="1.0" encoding="UTF-8"?>{document_prefix}'
            f'<w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>',
        )
        for name, data in (extra or {}).items():
            zf.writestr(name, data)
    return buf.getvalue()


def para(text: str, *, vanish: bool = False) -> str:
    props = "<w:rPr><w:vanish/></w:rPr>" if vanish else ""
    return f"<w:p><w:r>{props}<w:t>{text}</w:t></w:r></w:p>"


def xxe_docx() -> bytes:
    doctype = '<!DOCTYPE d [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
    return docx("<w:p><w:r><w:t>&xxe;</w:t></w:r></w:p>", document_prefix=doctype)


def zip_bomb_docx() -> bytes:
    """A docx with a part that inflates from about 50 KB to 50 MB."""
    return docx(para("hello"), extra={"word/media/padding.xml": b"\0" * (50 * 1024 * 1024)})


def xlsx(cells: dict[str, object] | None = None, *, sheets: int = 1) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    for ref, value in (cells or {"A1": "hello"}).items():
        ws[ref] = value
    for i in range(2, sheets + 1):
        wb.create_sheet(f"Sheet{i}")["A1"] = i
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def huge_xlsx(cells: int) -> bytes:
    from openpyxl import Workbook

    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Big")
    width = 50
    for r in range(cells // width + 1):
        ws.append([r * width + c for c in range(width)])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def xlsm_renamed() -> bytes:
    """A macro-enabled workbook saved with an .xlsx name: its content types and its
    vbaProject.bin say otherwise."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types("/xl/workbook.xml", XLSM_MAIN))
        zf.writestr("xl/workbook.xml", "<workbook/>")
        zf.writestr("xl/vbaProject.bin", b"\xd0\xcf\x11\xe0 not really a macro")
    return buf.getvalue()


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def pdf(pages: list[str]) -> bytes:
    """A minimal pdf with one line of Helvetica text per page (an empty string: no text)."""
    objects: list[bytes] = []
    n_pages = len(pages)
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n_pages))
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
    font = 3 + 2 * n_pages
    for i, text in enumerate(pages):
        content = f"BT /F1 12 Tf 72 720 Td ({_escape(text)}) Tj ET".encode() if text else b""
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {4 + 2 * i} 0 R "
            f"/Resources << /Font << /F1 {font} 0 R >> >> >>".encode()
        )
        objects.append(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return out.getvalue()


def encrypted_pdf() -> bytes:
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    for page in PdfReader(io.BytesIO(pdf(["secret"]))).pages:
        writer.add_page(page)
    writer.encrypt("pw")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()
