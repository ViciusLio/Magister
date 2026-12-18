"""pdf: the text layer only (ADR 0026, decision 2). No OCR.

Runs only inside the isolated extraction process: pypdf has had hang vulnerabilities
(CVE-2025-62707, CVE-2026-24688), so the hard timeout of that process is the last line of
defence. Needs the `documents` extra (`pypdf`). Hidden text (white on white, off-page, tiny
fonts) cannot be told apart from visible text: it is extracted like any other text."""

from __future__ import annotations

import io

from .limits import InputRefused, RunInputs

MiB = 1024 * 1024
MAX_STREAM_OUTPUT = 20 * MiB  # one decompressed stream
MAX_OBJECTS = 200_000  # the cross-reference table's declared size


def pdf_text(
    raw: bytes, limits: RunInputs, flags: set[str], budget: int
) -> tuple[str, dict[str, int]]:
    import dataclasses

    import pypdf

    # Lower pypdf's own ceilings (75 MB by default) for every decompression filter and the
    # declared stream length (pypdf's public Configuration API, pinned in the extra).
    known = {f.name for f in dataclasses.fields(pypdf.Configuration)}
    lowered = {
        name: MAX_STREAM_OUTPUT
        for name in known
        if name.endswith("_maximum_output_length") or name == "maximum_declared_stream_length"
    }
    pypdf.overwrite_configuration(pypdf.get_configuration().with_overwrites(**lowered))
    if not raw.startswith(b"%PDF-"):
        raise InputRefused("the file is not a pdf")
    try:
        reader = pypdf.PdfReader(io.BytesIO(raw), strict=False)
        if reader.is_encrypted:
            raise InputRefused("encrypted pdfs are refused")
        declared = reader.trailer.get("/Size", 0)
        if isinstance(declared, int) and declared > MAX_OBJECTS:
            raise InputRefused(f"the pdf declares more than {MAX_OBJECTS} objects")
        pages = len(reader.pages)
        if pages > limits.max_pdf_pages:
            raise InputRefused(
                f"the pdf has {pages} pages; this line accepts {limits.max_pdf_pages}"
            )
        out: list[str] = []
        size = 0
        found = False
        for number, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            found = found or bool(text)
            block = f"## Page {number}\n{text}"
            size += len(block.encode("utf-8")) + 2
            if size > budget:
                raise InputRefused(f"the extracted text is larger than {budget} bytes")
            out.append(block)
    except InputRefused:
        raise
    except Exception as exc:  # a malformed pdf: refused, with the reason's type only
        raise InputRefused(f"the pdf cannot be read ({type(exc).__name__})") from None
    if not found:
        raise InputRefused("the pdf has no text layer: OCR is not supported")
    flags.add("pdf_hidden_text_not_detectable")
    return "\n\n".join(out), {"pages": pages}
