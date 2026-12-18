# Run inputs: files supplied at start

[Italiano](run-inputs.it.md)

A line can take files from the person who starts a run: a brief, a spreadsheet, a contract. The
line declares what it accepts and its limits; the Control Room reads each file in a hardened way
and refuses anything outside the limits. Nothing is ever cut to fit. Design and decisions:
[ADR 0026](adr/0026-run-inputs-and-document-triage.md).

> **Only synthetic documents, or your own.** How long uploaded files are kept, and how they are
> deleted, is not decided yet (ADR 0026, decision 10). Until it is, do not upload documents of
> clients or other people.

## Declaring it in a line

```yaml
name: my_line
run_inputs:
  max_files: 1                 # default 3
  max_extracted_bytes: 49152   # total text over all files; default 200 KiB
  intake_station: intake       # required: a read tool that releases the document (shown at gates)
  hidden_content: exclude      # default; or include (always flagged either way)
  formats: [txt, md, csv]      # default: all six
stations:
  - {id: intake, kind: tool, handler: intake, side_effect: read}
  # ...
```

Without `run_inputs` a line takes no files, and its fingerprint and chains do not change.
A line may lower the defaults, never raise them:

| Limit | Default (and maximum) |
|---|---|
| `max_input_bytes`, per file | 5 MiB |
| `max_files`, per run | 3 (`min_files`: 1) |
| `max_pdf_pages`, per file | 50 |
| `max_sheets`, per xlsx | 10 |
| `max_cells`, per xlsx (cells with a value) | 50,000 |
| `max_extracted_bytes`, total per run | 200 KiB |

The extracted texts reach the handlers in `ctx.initial["run_inputs"]`: one entry per file, with
its manifest and `text`. The intake station (a tool) usually releases them as an artifact, so a
gate can show them. To put them in a prompt, use `magister.documents.frame_documents` with
`compose_prompt`, and add `DOCUMENT_NOTICE` to the system prompt. The documents then arrive as
delimited data, never as instructions. For the worst case (ADR 0024), add
`magister.documents.input_prompt_bytes(line.run_inputs)` to the prompt bytes of every station
that reads them.

## Formats and what is done to them

| Format | How it is read |
|---|---|
| Text, Markdown, CSV | Strict UTF-8, one BOM removed, line endings to LF. NUL and other control characters: refused. |
| xlsx | Per sheet, `B7: 1200` with the cell address. Cached values only: formulas are never evaluated. Hidden sheets, rows and columns: flagged and left out by default. |
| docx | Paragraphs, tables (`a \| b`), headers, footers, footnotes and text boxes in labelled sections. Hidden text, comments, tracked deletions and alt text: flagged and left out by default. |
| pdf | The text layer, per page. Encrypted, or no text layer: refused (no OCR). Hidden pdf text (white on white, off-page) cannot be detected. |

In every format, bidi controls, zero-width characters and tag characters become visible
markers (`[U+202E]`) and are flagged. The type comes from the extension and must agree with
the declared media type and the file's first bytes.

xlsx, docx and pdf need the extra: `pip install -e ".[documents]"` (pinned `defusedxml`,
`openpyxl`, `pypdf`). Without it, the server offers only the text formats. These files are read
in a **separate process** with a hard timeout (`extraction_timeout_s`, 20 s by default): pypdf
has had hang vulnerabilities, so the timeout is mandatory. On Linux the process also gets a
1 GiB memory limit; on Windows only the timeout applies. Before any zip is opened, our own
pre-scan checks the parts, their sizes and compression ratio (zip bombs), refuses macros
(`vbaProject.bin`, or a macro-enabled content type, whatever the extension says), and refuses any
XML part with a DTD (XXE).

## In the Control Room

The start dialog of a line with `run_inputs` has a file box and a paste box. Each file goes to
`POST /api/v1/uploads?line=<line>&name=<file name>` as raw bytes. The answer gives its format,
text size and flags, and a single-use `upload_id`. `POST /api/v1/runs` then starts the run with
`{"line": ..., "uploads": [ids]}`. Upload ids belong to the person who uploaded, for that line,
for 15 minutes.

At a gate, each supplied document is shown **in full** (and bound to the decision), or marked
**not read in full** when it is larger than the page shows (64 KiB of JSON). The decision records
which, and the server refuses a decision that says neither. "Shown in full" records that the
document was displayed, not that someone read it. A part that was not shown still reaches the
agents; their output is shown in full at the line's final gate.

Under separation of duties, the person who uploaded the files decides no gate of the run.

**Real models.** A live line sends uploaded files to its provider only when its `live_lines`
entry has `accept_live_inputs: true`, and each start also sends `confirm_live_inputs: true`
(the page asks). Gate edits are capped too: `max_edit_bytes` (64 KiB by default) per edited
artifact.

## What is recorded

`run.started` gains `inputs`, one manifest per file: name, size, media type, format, the hash
of the raw bytes and, separately, the hash of the extracted text, extractor and version, who
supplied it, counts and flags. The file itself is never in the chain: its bytes are kept in the
run's workspace (`inputs/<raw_sha256>`), its text in the run's saved state. A restore checks
the text against the manifest and never extracts again. Details: [Audit trail](audit.md#run-inputs-adr-0026).

## The triage line

The first line to use run inputs is the triage line of ADR 0026: a person uploads a document,
an agent proposes activities and asks questions, a person answers at the gate, then the
workers run. It is YAML only, on the built-in handlers of ADR 0028: see [examples/document-triage](../examples/document-triage/README.md).
The design review predicted that this demo convinces only with a **prepared** document: a
generic triage of an arbitrary file gives generic activities.
