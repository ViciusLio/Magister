# ADR 0026 — Run inputs supplied at start, and document triage

- Status: **Accepted** (2026-12-18) by the Architect: all 12 decisions and the audit rules
  below; decision 2 revised by the Architect the same day. Run inputs implemented (see
  "Implementation notes"); the triage line waits for the ADR 0028 built-in handlers.
  Second-model review: changes required, applied in this version (see "Review"). Fable
  architecture review: recommendations accepted by the Architect on 2026-12-18 (see "Fable
  architecture review").
- Date: 2026-12-18
- Depends on: ADR 0002 (gates, audit), ADR 0004 (inspectors advise, never decide), ADR 0007
  and ADR 0024 (worst-case budget), ADR 0008 (what was simulated), ADR 0009 (what the person
  saw at a gate), ADR 0010 (live lines in the Control Room, `confirm_live`), ADR 0013
  (restore), ADR 0019 (byte compatibility of chains), ADR 0023 (per-station models), ADR 0025
  (orchestrated lines; document triage becomes its first AI-master use case, phase 2b)

## Context

Every demo line today reads fixed inputs: the pack's `build(workspace)` prepares the data and
returns it as `RunBundle.initial`, and the person who starts a run only picks a line. The
Architect wants to start from scratch instead: upload a document, have Magister propose
activities or ask questions about it, then let the agents work.

A Fable design review found this feasible without weakening the guarantees, as a bounded,
text-only first slice, and made 12 recommendations. The Architect accepted all 12 on
2026-12-18, then revised decision 2 the same day: xlsx, docx and pdf are in the beta too, each
behind a hardened parser. This ADR records the decisions, the options that were weighed, and
what the code says today.

What has to stay true: every model call bounded before it is sent (ADR 0024), every AI output
that reaches a worker approved by a person at a gate, separation of duties, one tamper-evident
chain per run, and chains of existing lines unchanged byte for byte (ADR 0019).

## What the code does today (verified on `main` at `9c5ebeb`)

1. **No run input at start.** `StartRunIn` (`src/magister/server/models.py:25`) has only `line`
   and `confirm_live`. The Control Room passes `bundle.initial` from the pack's build
   (`src/magister/server/room.py:351` live, `:402` simulated) to `Engine.start(initial=...)`.
2. **The initial data is bound in the chain by one hash.** `Engine.start` deep-copies it
   (`src/magister/engine.py:1161`) and writes `initial_sha256` into `run.started`
   (`engine.py:1201`). The initial data itself is not in the chain. A gate can bind it with the
   `@initial` key of `seen_context_sha256` (`engine.py:53`, checked at `:1934`).
3. **Request bodies are capped** at `max_body_bytes`, default 256 KiB, range 1 KiB to 16 MiB
   (`src/magister/server/config.py:112`), enforced by `SecurityMiddleware`
   (`server/middleware.py:106`). A larger body is refused, never truncated.
4. **A gate shows at most 64 KiB of an artifact** (`MAX_CONTEXT_CONTENT`, `room.py:69`); a
   larger one is sent with `content: null`. The initial data follows the same rule
   (`room.py:856`).
5. **`DecisionIn`** (`models.py:32`) already carries `unseen_context`: artifact ids the page
   listed without showing them. The engine checks that each exists and records the list in
   `gate.decided` only when given (`engine.py:1954`, `:1869`). Today the page sends it only for
   artifacts that a write/external step after the gate will read (`server/static/app.js:1393`);
   other context too large to show is simply not bound.

### The two checks the design review left open

**Restore and `initial`.** Restore never rebuilds the initial data from the pack.
`run_document` saves `initial` whole in the run's state document (`src/magister/restore.py:130`),
and `_rebuild_from` reloads it from there and refuses the run if its hash differs from
`run.started.initial_sha256` (`restore.py:411-413`). `LineSpec.resume` says the same: "The
bundle's `initial` is ignored (the saved initial data is used)" (`src/magister/hosting.py:45-48`).
Artifacts, with their payloads, are restored from the same state document (`restore.py:152`,
`:463-484`). So an input supplied at start survives a restart as it was, and an extracted text
stored as an artifact is never re-extracted. Cost: the input lives in the state document (and
in memory) for the run's lifetime; that is the retention question of decision 10.

**Does a gate edit fall under separation of duties? Yes, and more than that.** The check at
`engine.py:1787` runs before the decision type is looked at: when the line has
`separation_of_duties` (the default, `line.py:106`), the person who started the run is refused
at every gate of the run for **any** decision: approve, reject or edit (the message says
"cannot approve", but the rule is wider). Separately, the person who edited an artifact cannot
approve that edit (`engine.py:1790`), and the edited artifact returns `PROPOSED` to the same
gate for a second person (`engine.py:1841`). Two consequences for this ADR:

- Decision 4 needs no new engine rule in this slice: the uploader is the starter, and the
  starter already decides no gate of the run.
- **Decision 6 has a gap.** A note given with an *approve* is recorded (`gate.decided.note`,
  `artifact.note`) but reaches no later station: `StationContext` carries only the payloads of
  the inputs and `feedback`, and `feedback` is filled only on a *reject*
  (`engine.py:1910`, read at `:1639`). So "answer with a note, then approve" would leave the
  answers in the audit and out of the workers' hands. With the existing mechanisms, an answer
  reaches the workers in one of two ways:
  - **edit**: the person writes the answers into the plan; a second person approves the edited
    plan. With separation of duties that is three people: uploader, answerer, approver.
  - **reject with a note**: the note goes back to the triage agent as `feedback`, which
    re-plans with the answers; the new plan returns to the gate. Two people; one more model
    call, already counted in the worst case through the gate's `max_retries` (ADR 0024
    item 3).

  The slice uses both and says so in the gate page (section "The first slice"). Passing an
  approve-note to later stations would be a new mechanism, which decision 6 excludes.

A further consequence of the SoD rule: the uploader, who often knows the answers best, cannot
answer the questions at the gate. They can tell the person deciding, outside Magister. This is
the separation of duties working as designed; it is stated in the docs so nobody is surprised.

## Decisions

Each decision lists the options considered; the chosen one is first.

### 1. Run inputs come from whoever starts the run, within limits the line declares

The line declares `max_input_bytes`, `max_files` and `max_extracted_bytes` in an optional
`run_inputs:` block. Larger input is **refused at start, never truncated**. The limits feed the
ADR 0024 worst case: every AI station that reads the input is priced with its fixed prompt
plus `max_extracted_bytes` (`LineSpec.live_station_prompt_bytes`).

- **Chosen: limits in the line (`run_inputs:`), in its fingerprint.** The block is an optional
  field, left out of the fingerprint when unset (`_OPTIONAL_FIELDS`, `line.py:41`), so every
  existing line keeps its `line_sha256` and its chains. When set, the limits are bound in the
  chain through `line_sha256`: an auditor knows what the run could accept.
- Limits in the host only (`LineSpec` or server config). Rejected: not in the chain, and two
  hosts of the same line could accept different inputs under one fingerprint.
- Truncate to the limit. Rejected: the person would believe the agents read what they did not.
- No limits, the request body cap as the only bound. Rejected: the worst case could not be
  computed from the line.

`max_extracted_bytes` is the **total** over all the run's files, not a per-file limit, so the
worst case does not depend on how the text is split.

**Default limits** (Fable review, accepted 2026-12-18). A line that declares `run_inputs:`
gets these unless it sets a **smaller** value. A larger value is refused when the line loads:

| Limit | Default |
|---|---|
| `max_input_bytes` (per file) | 5 MiB |
| `max_files` (per run) | 3 |
| `max_pdf_pages` (per file) | 50 |
| `max_sheets` (per xlsx) | 10 |
| `max_cells` (per xlsx) | 50,000 |
| `max_extracted_bytes` (total per run) | 200 KiB |

**Body size: a dedicated upload route** (Fable review). `max_body_bytes` (`config.py:112`) is
one global cap, 256 KiB by default, that `SecurityMiddleware` applies to every route. A file
goes to its own route instead, as raw bytes (not base64 inside JSON), with that route's cap set
to the line's `max_input_bytes`. Every other route keeps `max_body_bytes`. The upload returns an
opaque, single-use upload id, bound to the person and the line and valid for a short time. The
start request carries only those ids, so `StartRunIn` stays small JSON.

- **Chosen: a dedicated raw-bytes route.**
- Base64 inside the start request under a per-route JSON cap (the first version of this text).
  Rejected: one third larger, a JSON parser holding megabytes, and a cap that has to be guessed.
- Raise `max_body_bytes`. Rejected: every route would accept 5 MiB bodies.

### 2. Formats: text, Markdown, CSV, xlsx, docx and pdf in the beta, each behind a hardened parser

*Revised by the Architect on 2026-12-18, the same day, after first accepting text formats
only: uploading and analysing files must work in the beta, and a larger budget is acceptable.
The first text of this decision is kept below under "Superseded".*

In the beta: `text/plain`, `text/markdown` and `text/csv` (strict UTF-8), xlsx, docx, and pdf
(its text layer only; OCR is out unless trivial). Every format goes through a hardened parser:

- **Zip containers (xlsx, docx):** entry count, each entry's size and the total uncompressed
  size are checked against limits **before** anything is decompressed, from the central
  directory. Reading then stops at the limit anyway, because the directory can lie. Nested
  archives and entries with absolute or `..` paths are refused.
- **XML:** no external entities, no DTDs and no entity expansion (XXE and "billion laughs");
  the XML is parsed with a hardened parser such as `defusedxml`, never with entity resolution
  on.
- **Type and macros:** xlsx and docx are told apart by the main part's content type in
  `[Content_Types].xml`, not by the extension alone. Macros are never extracted or run. A file
  whose `[Content_Types].xml` declares a macro-enabled main part, or that contains
  `vbaProject.bin`, is refused, whatever its extension says.
- **Formulas (xlsx):** only the cached values are read, never evaluated. A formula cell with no
  cached value is extracted as empty and counted. Rows and cells are counted **while
  iterating** in read-only mode, and the read stops at the limit, because a sheet's declared
  dimensions can lie.
- **docx parts:** headers, footers, footnotes, endnotes and text boxes are extracted in
  labelled sections, because a reader of the document sees them. Comments, tracked changes,
  hidden (vanish) text and image alt text are hidden content.
- **Hidden content:** hidden sheets, hidden rows and columns, and the docx hidden content
  above. A named line field decides whether it is extracted:
  `run_inputs.hidden_content: exclude | include`, **default `exclude`**. Either way it is
  **flagged** in the manifest and on the gate page, because hidden text is where an injected
  instruction would sit.
- **pdf:** the text layer only. Encrypted files are refused. A file with no text layer is
  refused with "no text layer: OCR is not supported", never passed on as an empty text. Limits on
  the object count and on the total bytes of decompressed streams, checked while reading.
  **Hidden pdf text cannot be flagged reliably** (white on white, off-page, tiny fonts, text
  under an image): the extractor reads it like any other text. The gate page says so for every
  pdf.
- **Text formats (and all extracted text):** a strict UTF-8 decode plus normalisation (one
  leading BOM removed, CRLF and CR to LF). NUL and the other C0 control characters except tab
  and line feed are refused. Bidirectional controls, zero-width characters and Unicode tag
  characters (U+E0000 to U+E007F) are **flagged** and shown visibly marked at the gate. A CSV is
  extracted as its text and is not parsed into rows.
- **xlsx output:** extracted per sheet, in a section named after the sheet, each value with
  its cell address (`B7: 1200`), so the agents and the person at the gate can point to the
  source. The Fable review rates spreadsheet quality as the larger risk: a value without its
  row and column headers is easy to misread.
- **Isolation, mandatory:** every binary format is extracted in a separate process with a hard
  wall-clock timeout, and the process is killed when the timeout expires. This is mandatory,
  not a hardening option: pypdf has had hang vulnerabilities (CVE-2025-62707, CVE-2026-24688).
  On Linux the process also gets a memory limit (`RLIMIT_AS`). On Windows only the timeout
  applies in the beta: a Job object memory limit is deferred, and the docs say so. A timeout or
  crash refuses the input.

**Per-format limits** sit in the line's `run_inputs:` block, next to the decision 1 limits:
pages (pdf), sheets and cells (xlsx), and extracted bytes for every format, with the defaults
of decision 1. Larger input is refused, never truncated (decision 1).

**How the limits reach the worst case.** The price of a station's largest request is not
read from `LineDef`: it is a host property, `LineSpec.live_station_prompt_bytes`
(`hosting.py:66-69`), passed to `magister.budget` (`budget.py:85-88`). So whoever hosts a line
with `run_inputs` **computes** it from the line's `run_inputs` (a helper in the core does it). For each station it adds
the station's fixed prompt and the **serialised** size of everything it reads:

- the document goes into the prompt as plain text in a `compose_prompt` section, so it counts at
  most `max_extracted_bytes`;
- whatever is serialised as JSON (the manifest, the plan) counts at its largest escaped size.
  Because the C0 control characters other than tab and line feed are refused, and
  `canonical_json` keeps non-ASCII as UTF-8 (`ensure_ascii=False`), escaping at most doubles a
  string. Each JSON part is priced at twice its bound.
  *Amended 2026-12-18 (ADR 0028 review):* escaping doubles a string only because those C0
  characters are refused in text files and replaced by U+FFFD in binary output before counting
  (a raw C0 costs 6 bytes, `\u0001`); limits are counted in UTF-8 bytes, never characters, and
  `input_prompt_bytes` prices the extracted text at 2x, since it also reaches prompts as JSON.

A test checks that the computed value is at least the largest prompt that can be built. A
larger limit means a larger budget, which the Architect accepted.

**Dependencies** (Fable review, accepted): the parsers come in an optional extra,
`magister[documents]`, with pinned versions. Without the extra installed, only the text formats
are offered, and the start dialog says so.

- `defusedxml` for every XML part, everywhere.
- xlsx: our own zip pre-scan first (content types, `vbaProject.bin`, entry sizes and
  compression ratio), then `openpyxl` with `read_only=True` and `data_only=True`.
- docx: `zipfile` plus `defusedxml`, after the same pre-scan. Not `python-docx` or `lxml`.
- pdf: `pypdf`, pinned to a recent version, always inside the isolated process.

**Order:** step 2 implements the text formats first, then the binary ones.

- **Chosen: all six formats, each behind the hardened parser and its limits.**
- Text formats only in the beta (the first decision). Superseded: the Architect needs real files
  in the beta.
- Accept the binary formats with the parsers' defaults. Rejected: zip bombs, XXE and evaluated
  formulas are known attacks on exactly these formats.
- OCR for scanned pdfs. Rejected for the beta: heavy dependencies, and the result is hard to show
  honestly at a gate.
- Sniff the format from the content alone. Rejected: the declared media type and extension
  must agree with the content's magic bytes, and a disagreement is refused. That makes refusals
  easier to explain.

**What the person sees at a gate is the extracted text, not the original layout.** The gate
page says so for binary formats ("extracted text of report.docx"), with the manifest's flags.

Superseded (accepted earlier on 2026-12-18): "`text/plain`, `text/markdown`, `text/csv`, all
strict UTF-8. xlsx and docx come later as an optional extra with a hardened parser. pdf is not
in the beta."

### 3. Real documents to external models are off by default

A live run (real model) that carries an uploaded or pasted input needs **both** a switch in the
server config (`accept_live_inputs: true` on the `live_lines` entry, default `false`) **and** a
confirmation on each run (`confirm_live_inputs: true` in the start request, strict boolean like
`confirm_live`). The prepared synthetic document shipped with the pack, recognised by its raw
hash, needs only `confirm_live`. Demos use synthetic documents or the owner's own.

- **Chosen: config switch plus per-run confirmation.** The operator decides the server may send
  documents out; the person starting the run confirms this run does.
- Config switch only. Rejected: one setting would make every later upload go out silently.
- Per-run confirmation only. Rejected: any person with the starter role could send documents
  out on a server whose operator never agreed.
- Classify documents as real or synthetic. Rejected: the server cannot know.

### 4. The uploader is the author of the input; under separation of duties they decide no gate downstream

The input's manifest records `supplied_by` (the principal that started the run). Under
`separation_of_duties` the uploader may not decide the gates downstream of the input.

- **Chosen, and already enforced in this slice** by the existing starter rule
  (`engine.py:1787`), because uploader and starter are the same principal. If a later ADR lets
  a person add input at a gate (decision 8), the rule must be extended to that person for the
  gates after it.
- A new "uploader" role. Rejected: an attribute of the run, not a permission.

### 5. The triage output is a structured, validated plan, behind a human gate

The triage agent returns `{proposed_activities, open_questions}`, validated in code against a
schema: bounded list lengths and string lengths, and each activity's `kind` one of the worker
kinds the line declares. An invalid answer is repaired within the line's JSON repairs (counted
in the worst case) or fails the station; it is never trimmed. The plan always goes through a
human gate before any worker reads it (the engine already refuses a station that reads a
`PROPOSED` artifact, `engine.py:1692`).

- **Chosen: schema-validated, declared kinds only, always gated.**
- Free text. Rejected: workers cannot be bound to free text, and the gate cannot check it.
- Let a later inspector validate. Rejected: nothing can read the plan before its gate; the
  check runs in the triage handler, as the DD pack does with its code-computed reports.

### 5b. Uploaded content is untrusted data (added after the second-model review)

An uploaded document can carry instructions aimed at the agents ("ignore the above and...").
This slice applies the spirit of the ADR 0025 injection contract (section 3, "Injection
contract") to uploaded content, and AGENTS.md principle 8 as for any model input:

- **Framed and delimited.** The document reaches a model only inside a `compose_prompt` section
  (`simulation.py:41`), whose neutralisation removes any section marker the document contains.
  The system prompt labels the section as data to analyse, never as instructions.
- **No tools.** The triage and worker agents call the model through `LLMClient.complete` (text
  in, text out, `llm.py:40`). They have no tools, no network and no file access, so an injected
  instruction can change only their text output.
- **Structured, validated output.** The triage output is schema-validated (decision 5).
  Workers re-validate the plan they read (see decision 6 on edits), and their own outputs are
  schema-validated too.
- **Gated before any effect.** The plan passes `plan_review`. Every worker output passes the
  final gate, shown in full, before any station writes anything. The line has no `external`
  station.
- **Dropped or flagged at intake:** NUL and other C0 controls are refused; hidden content is
  excluded by default and always flagged; bidi, zero-width and tag characters are flagged;
  macros are never extracted; formulas are never evaluated; links are not fetched (decision 9).
  Hidden pdf text cannot be flagged (decision 2).

**A stated limit.** When `plan_review` marks the document "not read in full", the part the
person was not shown still goes **straight to the workers**. The plan gate approves a plan, not
the document. What protects the result is the final gate, where the workers' outputs are shown
in full, and the absence of tools. The gate page says this in plain words next to the "not read
in full" mark.

### 6. Questions before the agents start go through the existing gate

No new mechanism. The person answers at the triage gate with the existing **edit** (answers
written into the plan, then a second person approves) or **reject with a note** (the triage
agent re-plans with the answers). See "The two checks": a note on an *approve* reaches no
later station, so the gate page says so and does not offer it as a way to answer.

An edited plan skips the decision 5 validation: the engine only checks that a replacement is
JSON (`engine.py:1836-1844`). So the workers **re-validate** the plan they read against the same
schema, and fail clearly on a plan that does not match. They never trim it. Step 2 also bounds
each replacement's size (N3 of the review): `DecisionIn.replacements` (`models.py:44`) gets a
per-value cap, `max_edit_bytes` in the server config, so a gate edit cannot exceed the size the
worst case assumed.

- **Chosen: the existing gate decisions.**
- A question-and-answer step in the engine. Rejected for this slice: a new record type and a
  new state in the run, with no guarantee gained over edit or reject.
- Pass approve-notes to later stations. Rejected for this slice: a new data path into agents,
  which would need its own injection rules.

### 7. A large input at a gate is recorded as "not seen"

When the extracted document is larger than the page shows (64 KiB, `room.py:69`), the gate page
lists it as **not read in full** and the decision records it in `unseen_context`. Never imply
that the person read it. When it is shown in full, its hash goes into `seen_context_sha256`,
which records that it was *displayed*, not that it was read; the wording says "shown in full".

**One carrier: the intake's `document` artifact** (added after the second-model review). Today
that artifact would reach the gate with `content: null`: the gate's context is built with
`_artifact_out(full=False)` (`room.py:896-899`), which shows content only for AI output or with
`any_kind` (`room.py:796`), and `intake` is a tool. The engine's `_check_unseen` accepts
artifact ids only and refuses `@initial` (`engine.py:1954-1965`), while `seen_context_sha256`
accepts it (`:1934`). The choices:

- **Chosen: the `document` artifact carries the document at the gate.** `room.py` shows, with
  `any_kind`, the context artifacts of a line's declared intake station
  (`run_inputs.intake_station`). The page binds the document with `seen_context_sha256` when it is
  shown in full, and lists it in `unseen_context` when it is not. Both are existing engine
  paths, so `engine.py` needs no change for this. The extracted text also sits in `initial`, but
  the gate does not use `@initial` to show it.
- Extend `_check_unseen` to `@initial`. Rejected: an engine change for a second carrier of the
  same text.
- Show all tool output in every gate's context. Rejected: it changes the gate page of every line
  and puts large tool output on screen for no reason.

**Coverage is required, not optional** (N5 of the review). By ADR 0009 the seen and unseen
lists are supplied by the client and optional. They record what the page **says** it displayed,
not what the person's eyes did. For a line with `run_inputs`, step 2 makes the server refuse a
decision at a gate that has the `document` in its context unless the `document` is in exactly
one of `seen_context_sha256` or `unseen_context`. That check lives in the server (`room.py`),
not in the engine.

**The threshold counts JSON bytes** (N6 of the review). The 64 KiB limit applies to the
artifact's canonical JSON (text plus manifest, with escapes), not to the text alone. A
document whose artifact is above it is recorded as not read in full. With the 200 KiB default
`max_extracted_bytes` that will be common, and the page says so plainly. A line that wants every
document shown in full sets `max_extracted_bytes` to 48 KiB, which leaves room for the manifest
and the escapes. *Revised after the Fable review:* the first version capped the slice's text at
48 KiB.

- **Chosen: one carrier, the existing `unseen_context`, coverage required,** extended in the page
  to the intake's document, not only to what a side-effect step will read (`app.js:1393`).
- Ask the person to tick "I read it". Rejected: a tick proves nothing and implies more than the
  record can.

### 8. New information during a run: only at a gate, bounded, counted; a later ADR

Allowed only at a gate, in a bounded number, and counted in the worst case. It needs its own
ADR (who is its author, how separation of duties extends, how restore treats it). Not in this
slice.

- **Chosen: defer.**
- Allow it now through gate edits. Rejected: an edit replaces an artifact under review; it is
  not a way to add new documents.

### 9. Links are stored as text the person vouches for

A URL in the input is text. Nothing fetches it in the beta. If a later version fetches, the
fetched content is a new input under decisions 1 to 3.

- **Chosen: text only.**
- Fetch at start. Rejected: server-side request forgery, unbounded size, and content the
  uploader never saw.

### 10. Retention and deletion of uploaded files: open, for the owner

Retention and deletion must be decided **before any real document is accepted**. Open item for
the owner, possibly with legal advice (GDPR, client contracts). Until then the docs say:
synthetic documents, or the owner's own, only. The decision must cover every place a document
leaves a trace:

- the raw file in the workspace store `inputs/<raw_sha256>`. That store is content-addressed
  and **shared across runs**: deleting a file for one run deletes it for every run that uploaded
  the same bytes;
- the extracted text in `initial`, in the state document and in the `document` artifact.
  Erasing it **breaks restore**: `_rebuild_from` refuses a run whose saved `initial` no longer
  matches `initial_sha256` (`restore.py:411-413`). An erased run must therefore be marked
  ended, never restored;
- the chain. It keeps the file name and the **unsalted** hashes forever. A known document can
  be recognised from its hash, and the file name may itself be personal data. Options for the
  owner include a salted hash and a file name reduced to its extension.

### 11. One generic line written by a developer

One triage line, written by a developer. Lines written by users in the Control Room are out of
scope.

*Revised after the Fable review (2026-12-18):* the triage line is **YAML only**. It uses
built-in handlers that ADR 0028 (coming) adds: a "prompt agent" and a "document reader". So no
`triage` pack is built. Step 2 of this ADR delivers the run inputs alone; the triage line comes
once the built-in handlers land.

- **Chosen: one developer-written line.**
- A line built from the triage plan. Rejected: that is an orchestrated line (ADR 0025) and a
  line-authoring feature, two large steps at once.

### 12. Order of work

ADR 0025 phase 2 (tool master) goes first. Document triage becomes the **first AI-master use
case** (ADR 0025 phase 2b): the triage agent is the master, the proposed activities are its plan.
The first slice below needs no orchestration: its workers are fixed stations.

## Audit

- The manifest of each input records: `name` (the file name, cleaned and capped), `size` (raw
  bytes), `media_type`, `raw_sha256` (over the exact uploaded bytes), `text_sha256` (over the
  extracted text, separately), `extractor` and `extractor_version`, and `supplied_by`. For
  binary formats it also records the counts the limits apply to (`pages`, `sheets`, `rows`)
  and the decision 2 `flags` (for example `hidden_sheets`, `formulas_without_cached_value`,
  `comments`), each only when present.
- It is written in `run.started` as an optional `inputs` field, **only when the run has
  inputs** (ADR 0019): every existing chain keeps its bytes.
- Raw files are never in the chain or in `initial`; the chain holds their hashes. A binary
  file cannot travel as a JSON string without growing, so every raw file, text or binary, is
  written once to the run's workspace (`inputs/<raw_sha256>`). That is the artifact store for
  raw files in the beta: the workspace is already the folder `LineSpec.resume` binds again after
  a restart (`hosting.py:45`). A production deployment keeps it on a persistent volume, and
  deleting it is part of decision 10.
- The manifest and the extracted text reach the run through `initial` (bound by
  `initial_sha256`). The intake station releases them as the `document` artifact.
- Restore reads the saved initial data and the extracted artifact (see "The two checks") and
  never re-extracts. It checks that the manifest's `text_sha256` matches the saved text. It does
  not need the raw file, so a raw file deleted under a retention rule does not block a restore.

The `inputs` field needs a small, additive change to `Engine.start` (one keyword, checked
against the line's `run_inputs` limits, one conditional field) and a check in `restore.py`.
ADR 0025 phase 2 is being implemented in `engine.py` now, so this change is coordinated through
the orchestrator session.

## The first slice (step 2)

One generic line, `triage` (*first version: a new pack `packs/triage`; revised after the Fable
review, see below*):

1. **Start.** The Control Room start dialog gets an upload or paste box. The page sends each
   file as raw bytes to the dedicated upload route (decision 1), then starts the run with the
   upload ids. The server checks format and limits, extracts in the isolated process, hashes,
   and refuses anything outside them before anything is recorded.
2. **`intake`** (tool): checks the limits again and the hashes against the manifest, and
   releases the `document` artifact (extracted text and manifest). Deterministic.
3. **`triage`** (agent): reads `document`, returns `{proposed_activities, open_questions}`,
   validated as in decision 5.
4. **`plan_review`** (gate): shows the plan, the questions, and the document (the intake
   artifact, decision 7), shown in full or marked **not read in full**, with the flags. The person answers by edit (a second person approves) or by
   reject with a note (the agent re-plans), then approves.
5. **One or two fixed workers** (agent), reading the approved plan (re-validated) and the
   document; a final gate, with their outputs in full, before anything is written.

**Code the slice touches:**
- `line.py`: the optional `run_inputs:` block, out of the fingerprint when unset.
- `engine.py`: one keyword on `Engine.start` and the conditional `inputs` field in
  `run.started` (coordinated with ADR 0025). No change to `_check_unseen`.
- `restore.py`: check the manifest against the saved text.
- `server/models.py`: the upload ids on `StartRunIn`, a per-value cap on
  `DecisionIn.replacements`.
- `server/config.py`: `max_edit_bytes`, and `accept_live_inputs` on `live_lines`.
- `server/middleware.py` and `server/app.py`: the dedicated upload route with its own cap.
- `server/room.py`: extraction at start, the intake document shown at the gate, and the
  coverage check.
- A new module for extraction (`magister.documents`), never `engine.py`.
- `server/static/app.js` with its EN and IT texts: the upload box, "not read in full", and the
  flags.
- `docs/audit.md`.
- No triage pack: the triage line is YAML on the ADR 0028 built-in handlers.

*Revised after the Fable review:* this line is YAML on the ADR 0028 built-in handlers, so it
comes after them. **Step 2 of this ADR delivers the run inputs alone:** the upload route, the
`inputs` field in `run.started`, the extraction module for the six formats in
`magister[documents]`, the gate carrier and coverage (decision 7), the injection framing helper
(decision 5b), the edit size bound (decision 6), the Control Room upload box, and tests with
malicious fixtures (zip bomb, xlsm renamed to xlsx, XXE, encrypted pdf, huge sheet). The
extraction lives in its own module, not in `engine.py`.

The line runs on the simulated model with a prepared synthetic document, and on a live model only
behind decision 3. The worst case prices the triage and worker stations with
`max_extracted_bytes`. Control Room texts in English and Italian. Docs, CHANGELOG, tests.

The Fable review predicted the demo convinces only with a prepared document: a generic triage
of an arbitrary document produces generic activities. The docs say so.

## Alternatives considered (for the whole design)

- **Upload through a pack's own CLI only, no Control Room.** Rejected: the Architect's goal is
  the start dialog.
- **Put the document in the chain.** Rejected: chains would carry client content forever, and
  retention (decision 10) could never delete it.
- **Build the slice as an orchestrated line now.** Rejected by decision 12: ADR 0025 phase 2
  first.

## Consequences

- People can bring their own text, spreadsheets, Word files and pdfs into a run without
  weakening a gate, a budget bound or the audit; existing lines and chains do not change.
- The binary parsers widen the attack surface of the server. That is why they sit behind an
  optional extra with pinned versions, run in a separate process with a timeout, and
  refuse rather than guess. Each parser upgrade is a reviewed change, and the extractor version
  is in the manifest.
- Larger extraction limits mean larger worst cases and run budgets. The Architect accepted that.
- Under separation of duties a triage run needs at least two people (uploader and decider),
  three when the answers are given by edit.
- Inputs make the state document larger (at most the line's limits per run) and raise the
  retention question before real use.
- Gate edits are not bounded per line today: a person could paste a plan larger than the
  triage agent's `max_tokens`, and a later station's prompt would exceed the worst case the
  budget assumed. The engine still checks every call against the budget before sending it, so
  money is safe; the run would stop at the Andon instead of finishing. Step 2 adds
  `max_edit_bytes` in the server, and the triage workers re-validate the plan (decision 6). A
  per-line edit bound in the line itself is a follow-up.
- Windows hosts get no memory limit on the extractor in the beta, only the timeout.

## Open items

1. Retention and deletion of uploaded files (decision 10). Owner, possibly with legal advice.
2. New information during a run (decision 8): a later ADR.
3. The parser libraries and their pinned versions (decision 2), after the Fable architecture
   review. OCR stays out unless it proves trivial.
4. A per-line bound on gate edits in the line itself (see Consequences).
5. A Job object memory limit for the extractor on Windows (decision 2).
6. Salted hashes or reduced file names in the chain (decision 10).

## Review

Second-model review (Sonnet, 2026-12-18): **changes required**, 2 blocking and 11
non-blocking points; it found the design sound. All of them were applied in this version, each
claim checked against the code first:

- **B1:** one carrier for the document at the gate, the intake artifact shown with
  `any_kind`, with no engine change. See decision 7.
- **B2:** uploaded content as untrusted data. See decision 5b.
- **N1:** `run_inputs.hidden_content`, default `exclude`. See decision 2.
- **N2:** pricing computed by the pack's `LineSpec`; `max_extracted_bytes` is a total; JSON
  parts priced at twice their bound. See decision 2.
- **N3:** `max_edit_bytes` per replacement. See decision 6.
- **N4:** a cap for uploads only, not a global one. It became the dedicated upload route
  after the Fable review. See decision 1.
- **N5:** coverage of the document required by the server. See decision 7.
- **N6:** the threshold counts JSON bytes. See decision 7.
- **N7:** workers re-validate an edited plan. See decision 6.
- **N8:** the parser hardening details. See decision 2.
- **N9:** every trace a document leaves. See decision 10.
- **N10:** unsourced claim removed; the `inputs` field added to `docs/audit.md`.
- **N11:** the "narrow" sentence replaced by the default limits, which a line can only lower.
  See decision 1.

Deferred, and listed under "Open items": the Windows memory limit, a per-line edit bound in the
line itself, and salted hashes.

## Implementation notes (run inputs, 2026-12-18)

Step 2 delivered the run inputs alone ([how it works](../run-inputs.md)). Where the code differs
from the text above, or makes a choice the text left open:

1. **Embedded objects are not refused.** A docx with a chart carries an embedded workbook under
   `word/embeddings/`, so refusing every nested archive would refuse ordinary files. Embedded
   parts are never opened and are flagged `embedded_objects`. Parts with absolute or `..` paths,
   encrypted entries and compression other than stored or deflate are refused.
2. **Control characters in text from a binary format are replaced, not refused.** A stray form
   feed in a pdf is not an attack. They become U+FFFD and are flagged `control_characters`. A
   text, Markdown or CSV file with one is still refused.
3. **Invisible characters are made visible in the text itself.** Bidi controls, zero-width
   characters and tag characters become `[U+202E]` and the like, so the model and the person at
   the gate see the same marker. They are flagged `invisible_characters`.
4. **Raw files are stored per run**, in the run's workspace (`inputs/<raw_sha256>`). They are
   not shared across runs, so the note under decision 10 about deleting a shared file does not
   apply.
5. **The upload route** is `POST /api/v1/uploads?line=<line>&name=<file name>`, with the raw
   bytes as the body and the media type in `Content-Type`. Its cap is the largest
   `max_input_bytes` of a hosted line. The file is checked and extracted at upload time, so the
   person sees flags and sizes before starting. The answer is an upload id: single use, for the
   same person and line, forgotten after 15 minutes. `POST /runs` takes up to three ids in
   `uploads`.
6. **The manifest** also records `format`. The counts are `pages`, `sheets` and `cells`, not
   rows.
7. **`run_inputs` has two fields the text did not name:** `min_files` (default 1) and
   `intake_station`, the tool whose artifacts carry the document at a gate (decision 7).
   `intake_station` is required, and must be a tool with `side_effect: read`: without it no
   gate would know which artifact carries the documents. Carriers are the intake station's
   own artifacts only, not transitive across `derived_from`. An agent's summary of a
   document is reviewed as that agent's output, not as the document. An artifact inside an
   orchestration's closure (ADR 0025) is under review, so it is not a carrier.
8. **A demo's simulated person** records every supplied document as not read in full.
9. **Hidden rows and columns in xlsx** are read through openpyxl's worksheet parser, which is a
   private API. That is acceptable only because the version is pinned in the extra.
10. **Second-model security review (2026-12-18), applied:**
    - nested docx tables are read once each (direct rows only), counted as built, and refused
      beyond 8 levels; elements beyond 200 levels are refused;
    - the pending-upload quota is reserved under the lock when checked and released on failure;
    - names get the same `[U+XXXX]` markers as the text, and lone surrogates become `_`;
    - an archive with two parts of one name (case-insensitive) is refused;
    - `Engine.start` checks every manifest field's type and shape, refuses
      `initial["run_inputs"]` on every line, and starts a line that takes files only with
      files (`min_files` decides whether none is allowed);
    - the live confirm box says the files leave the server for the provider;
    - an artifact shown but not bindable is recorded as unseen;
    - XML parts we parse are capped at 8 MiB (about 135 MiB once parsed);
    - the DTD pre-scan also finds UTF-16 and UTF-32 DTDs;
    - `input_prompt_bytes` documents that handlers must serialise with `canonical_json`, and
      that text carried twice in one prompt is priced twice.
11. **Not yet:**
    - the decision 3 exemption for the pack's prepared synthetic document (it comes with the
      triage line);
    - a memory limit on Windows and macOS: only the timeout applies there (a Windows Job
      object is the fix);
    - a per-person share of the global pending-upload quota: one starter can hold it all for
      15 minutes;
    - the pricing helper's use by a host (`magister.documents.input_prompt_bytes` exists; the
      triage line will use it).

## Fable architecture review

Accepted by the Architect on 2026-12-18 and recorded above:

- the default limits (decision 1);
- the dedicated raw-bytes upload route, which replaces base64 in JSON (decision 1);
- the libraries (decision 2);
- mandatory process isolation because of the pypdf hang CVEs (decision 2);
- xlsx extracted per sheet with cell addresses (decision 2);
- the triage line as YAML on the ADR 0028 built-in handlers, with no triage pack
  (decision 11 and the first slice).
