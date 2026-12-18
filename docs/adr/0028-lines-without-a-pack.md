# ADR 0028 — Lines without a pack: YAML files, `magister run`, built-in handlers

- Status: **Proposed** (2026-12-18). The Architect approved the goal ("Magister usable without
  writing a Python pack") after the Fable architecture review of 2026-12-18; the decisions
  below are open until the Architect decides them.
- Date: 2026-12-18
- Depends on: ADR 0002 (gates, audit), ADR 0010 (live lines), ADR 0013 (restore), ADR 0016
  (fingerprint rule for optional fields), ADR 0023 (per-station model and `max_tokens`),
  ADR 0024 (worst-case budget), ADR 0026 (run inputs, Accepted 2026-12-18: its triage line is
  YAML on this ADR's built-in handlers, with no triage pack)
- Touches the same file as: ADR 0025 phase 2 (`orchestrates:` in `line.py`), ADR 0026
  (`run_inputs:` in `line.py`). Edits to `line.py` go through the orchestrator session.

## Context

What the code does today (verified on `main` at `9c5ebeb`):

- A line reaches the Control Room only through the `magister.lines` entry point
  (`hosting.py:21`, `discover_lines`). `ServerConfig.lines` (`server/config.py:115`) is an
  allow-list of installed names, not a folder. So "my line in the app" means a Python package,
  a `LineSpec`, a `build(workspace)` and `pip install`. The smallest shipped pack (dd) is 1,357
  lines.
- The CLI has no `run` command (`cli.py:41-150`: version, demo, serve, models, audit, costs).
- `StationDef` (`line.py:48-61`) has no prompt field, and there is no built-in handler: every
  agent and inspector station needs a Python function.
- As a library a 15-line line already works (YAML, one handler, `Engine.start`, run by the
  review today, status `AWAITING_GATE`), but nothing documents it.

The engine's checks (gates before side effects at load, separation of duties, the audit chain,
the budget Andon) live in `LineDef` validation and in `Engine`. They do not depend on how a
line was packaged. This ADR changes only how a line is **found** and how its **handlers are
bound**; it adds no path around those checks.

## Decisions (each with options and a recommendation)

### 1. Where YAML lines come from in the Control Room

- **a. `line_files:` in the server config (recommended).** An explicit list of YAML files,
  each `{file, handlers?, answers?}` (decisions 5 and 7). Read once at startup; a file that
  fails to load stops the server with the reason (like a bad `live_lines` entry), never
  skipped silently. The line's `name` is its key; a key that an installed pack also registers
  is refused at startup, not guessed. `lines:` (the allow-list) and `live_lines:` (ADR 0010
  opt-in to a real model) apply to these lines unchanged.
- b. `lines_dir:` a folder scanned at startup. Simpler to use, but any file dropped into the
  folder becomes runnable: the set of lines is no longer written in the reviewed config.
- c. Both. More to document and test for little gain in the beta.

The config file is the trust boundary: whoever writes it already chooses principals, keys and
live providers. The Control Room never accepts a line from a browser (out of scope, as in
ADR 0026 decision 11). A changed file takes effect at the next start; a restored run keeps the
line recorded in its state (ADR 0013), so its handlers keep reading the prompt it started with
(decision 3).

### 2. `magister run line.yaml` in the CLI

- **a. One command, simulated by default (recommended).**
  `magister run line.yaml --as alice [--input key=value | --input-file data.yaml]
  [--answers answers.yaml] [--handlers my_handlers.py] [--decisions decisions.yaml]
  [--db audit.db] [--live --provider NAME [--budget-usd X] [--allow-low-budget]]`.
  At a gate it asks on the terminal (approve, reject with a note, show the artifact) and for
  the decider's id; with `--decisions` (or without a terminal) it reads the decisions from the
  file, so CI can run it. Separation of duties is enforced as everywhere: the decider must not
  be the starter (`--as`). At the end it prints the status, the final artifacts and the result
  of verifying the run's chain.
- b. Stop at the first gate and print the request id; a second command decides. Needs run
  persistence in the CLI; more moving parts.

CLI identities are **self-asserted**: the CLI is for trying and testing a line, not evidence
that two different people decided. The docs and the command's help say so. `--live` follows
ADR 0024 exactly as the pack demos do: no budget given means the computed worst case; a lower
budget is refused unless `--allow-low-budget`.

### 3. The built-in "prompt agent": prompt and output schema in the YAML

A station names `handler: builtin.prompt_agent` and carries a `prompt:` block:

```yaml
- id: summary
  kind: agent
  handler: builtin.prompt_agent
  inputs: [intake]
  max_tokens: 1500
  prompt:
    system: You summarise documents for an operations team.
    template: |
      Summarise the document below in at most five points.
      {inputs.intake.text}
    output_schema:
      type: object
      properties:
        points: {type: array, maxItems: 5, items: {type: string, maxLength: 400}}
      required: [points]
    repairs: 1
```

Sub-decisions:

- **3a. Where the prompt lives: a `prompt:` block on `StationDef` (recommended)**, rather than
  a top-level `prompts:` map keyed by station id. The generic handler then reads its prompt from
  `ctx.station`, which is the station the run recorded, so a restored run uses the prompt it
  started with. Valid on agent and inspector stations only, and only with a `builtin.` handler.
- **3b. Template language: plain placeholders, not Jinja (recommended).** Only
  `{initial.KEY}`, `{inputs.STATION}` (the whole payload as JSON) and `{inputs.STATION.FIELD}`.
  No expressions, loops or filters, so no template can run code. Every placeholder is checked
  at load: the station must be in `inputs:`, an unknown placeholder refuses the line. Inserted
  values are untrusted data: their section markers are neutralised (`compose_prompt`, ADR 0026
  5b); reviewers' notes go in a `feedback` section after the template. Alternative: Jinja in a
  sandbox. Rejected: larger attack surface and output-size bounds become hard to compute.
- **3c. Output validation: a JSON Schema subset compiled to a pydantic model at load
  (recommended).** Types object, array, string, number, integer, boolean; `enum`, `required`,
  `maxLength`, `maxItems`, `minimum`, `maximum`, `description`. `additionalProperties` is
  always false. Every string gets a `maxLength` and every array a `maxItems` (defaults 4,000
  characters and 50 items, if the YAML does not set them), so the largest valid answer is
  computable (decision 5). A schema outside the subset refuses the line at load. The answer is
  parsed and repaired with the existing `complete_structured` (`structured.py`), at most
  `repairs` times (0 to 3, default 1), each repair an audited, budget-checked call.
  Alternative: the `jsonschema` library, full standard. Rejected for the beta: a new core
  dependency, and unbounded schemas make the worst case uncomputable.
- **3d. Prompt files.** `template_file: prompts/summary.md` (and `system_file:`) is allowed,
  resolved relative to the YAML file, never outside its folder, at most 64 KiB, and **inlined at
  load**: the `LineDef` holds the text, never the path (decision 4).

### 4. Prompts and schemas are part of the line fingerprint

- **Chosen (recommended, no real alternative): the whole `prompt:` block is in
  `LineDef.fingerprint()`**, with file templates inlined before hashing. A changed prompt,
  schema or repair count is a changed line: a new `line_sha256` in `run.started`, and the
  engine's live fingerprint check (`engine.py:1235`) covers it. The block is left out when unset
  (the ADR 0016 / ADR 0023 rule, `_OPTIONAL_FIELDS`), so every existing line keeps its
  fingerprint and every recorded chain keeps verifying.
- The answers file (decision 6) and the `handlers` module (decision 7) are **not** in the
  fingerprint: they are what the host binds, like a pack's code today. A simulated run already
  records `model_simulated`; the CLI and server also record the answers file's SHA-256 in the
  run's host data, so a simulated story can be traced to its script.

### 5. The worst-case budget for YAML lines (ADR 0024)

The ADR 0024 formula is unchanged: sum over AI stations of runs x asks per run x (1 + JSON
repairs) x per-call bound. What a pack supplied by hand is computed from the YAML:

- **Asks per run: 1.** The prompt agent makes one ask plus its repairs.
- **JSON repairs: the station's `repairs`.** This makes the worst case per station, not the
  line-wide `live_json_repairs` a pack gives today: a small extension of `magister.budget`
  (a per-station repairs mapping, same shape as `station_prompt_bytes`).
- **Prompt bytes per station: computed (recommended).** The system text plus the template,
  plus, for each placeholder, the largest value it can hold, priced with ADR 0026's rule (plain
  text, such as the document, at its bound; anything serialised as JSON at twice its bound,
  since escaping at most doubles a string), by the same core helper: an upstream prompt agent's largest
  valid answer (computable from its schema, decision 3c); an `{initial.KEY}` bounded by the
  ADR 0026 limits (`run_inputs.max_input_bytes` or `max_extracted_bytes`), and refused at load
  if the line declares no bound for it; the feedback section bounded by the gate note limit
  (4,000 characters, `server/models.py:34`) times the station's possible re-runs; the repair
  prompt's echo (2,000 characters plus the error). One token per byte, as in ADR 0024. A
  station reading a tool's output (a Python handler) has no schema: its bound must be declared
  on the station (`max_input_bytes:` in the `prompt:` block) or the line is refused for live
  use. Alternative: one line-level `live_prompt_bytes` as packs do. Simpler, but it either
  overprices small stations or underprices large ones.
- **`max_tokens`: required on every prompt-agent station (recommended).** The per-call bound
  then comes from the line itself, not from a provider default the line author never sees
  (the dd pack's token-limit fix of PR #63 came from exactly that). Alternative: optional,
  falling back to the model config as in ADR 0023.

The bound is a bound, not a guess: the engine still checks every real call before it is sent
and stops at the Andon if the run budget would be passed. A wrong computation can only stop a
run early, never let it overspend.

### 6. Simulated runs without a pack

- **c. Both, answers file first (recommended).**
  - **An answers file** (`answers.yaml`): station id -> list of answers, each a text, a mapping
    (sent as JSON), or `{when: [fragments], section: feedback, answer: ...}` for an answer
    that depends on a reviewer's note. It feeds the existing `SimulatedLLM` and `When`
    unchanged, so the story is scripted exactly as a pack scripts it.
  - **Without an answers file: a generic simulator** that answers each prompt-agent station
    with the smallest valid instance of its schema (first enum value, minimum numbers, empty
    or one-item arrays, strings like `"<summary.points[0]>"`). Every YAML line therefore runs
    end to end on first try, with no keys and no script. The page and the CLI label such runs
    "generic simulated answers".
- a. Answers file only. Every new line needs a script before its first run.
- b. Generic simulator only. Cannot show a rejection changing the answer.

### 7. What stays Python

- **Side-effect tools** (`side_effect: write` or `external`) and any deterministic logic:
  Python handlers. No built-in tool writes or calls out in the beta.
- **Recommended: a handlers file without a pack.** `--handlers my_handlers.py` (CLI) or
  `handlers:` on a `line_files` entry (server) names a Python file that defines a `HANDLERS`
  dict. It is code chosen by whoever runs the CLI or writes the server config, the same trust
  as installing a pack; it is never read from the line YAML itself. Names starting with
  `builtin.` are reserved and refused in it. Alternative: Python handlers only through packs.
  Simpler to secure, but leaves the "15-line" user with no step between YAML-only and a pack.
- A line naming a handler that neither the built-ins nor the handlers file provide is refused
  at load, before any run.
- **Unchanged for every line, YAML or pack:** `LineDef` validation refuses an ungated path from
  AI output to a side effect at load; AI stations cannot have side effects; gates, separation
  of duties, the audit chain, the fingerprint check and the budget Andon are the engine's and
  are not touched. A YAML line goes through the same `LineDef.from_yaml` and the same `Engine`.

### 8. The built-in "document reader"

- **Recommended: `builtin.document_reader`**, a deterministic `kind: tool, side_effect: read`
  station that is the generic form of ADR 0026's `intake`: it re-checks the run inputs'
  limits and the manifest hashes against the extracted text in `initial`, and releases a
  `document` artifact (`{text, manifest}`) that downstream prompt agents read as
  `{inputs.intake.text}`. It is the line's `run_inputs.intake_station`, so ADR 0026's gate
  coverage rules apply to it. It extracts nothing: extraction stays in the server at start
  (ADR 0026). Its output size is `max_extracted_bytes` plus the manifest, which feeds
  decision 5.
- Alternative: an `intake` handler in a triage pack. Rejected by the Architect's acceptance of
  ADR 0026 (Fable review): the triage line is YAML only, with no triage pack.
- This part needs ADR 0026 step 2 (run inputs in `initial`); the prompt agent, `line_files` and
  `magister run` do not. The triage line is the first real user of both built-ins.

### 9. Where the code goes

- **Recommended:** a new core module `magister/builtins.py` (the two handlers, the schema
  subset, the placeholder check, the prompt-bytes computation, the generic simulator) and
  `magister/yamlline.py` (YAML file -> `LineSpec`: build, build_live, resume, per-station
  prompt bytes). Built-in handlers are stateless and read everything from `ctx`, so `resume` is
  trivial and YAML lines survive a restart.
- `line.py`: the optional `prompt:` block on `StationDef` and its load checks (coordinated with
  ADR 0025's `orchestrates:` and ADR 0026's `run_inputs:`).
- `budget.py`: per-station repairs. `server/config.py`: `line_files`. `hosting.py` or the
  server's line registry: merge YAML lines with discovered packs. `cli.py`: `run`.
- **`engine.py`: no change expected.** Built-in handlers are ordinary handlers passed in the
  handler mapping.

### 10. Order of work

1. `prompt:` block, schema subset, `builtin.prompt_agent`, generic simulator, `magister run`
   (simulated). 2. `line_files` in the server, live via `live_lines`, computed budget.
3. `builtin.document_reader` after ADR 0026 step 2. 4. The page "Your first line in 10
minutes" (EN and IT) with the library example and a YAML-only line, both run in CI.

Effort (agent-session days, low confidence): 1 + 1 + 0.5 + 0.5, plus the second-model review.

## Audit

No new record type. `run.started` already records `line_sha256`, which now covers prompts and
schemas when set. A prompt agent's calls are ordinary `llm.call` records (repairs with
`purpose: json_repair`). The host data of a simulated run records the answers file's SHA-256,
or `generic` for the generic simulator.

## Consequences

- A first line needs one YAML file: `magister run line.yaml` works without keys, without a
  package and without a script.
- Prompts become reviewable, diffable configuration, and a prompt change is visible as a new
  line fingerprint in every audit record.
- The schema subset is deliberately smaller than JSON Schema; some shapes need a Python handler.
- The computed prompt bound is conservative: YAML lines may get larger default live budgets than
  a hand-tuned pack. `budget_usd` in the live config still overrides it (ADR 0024 item 2).
- The CLI's self-asserted identities make `magister run` unsuitable as evidence of separation
  of duties; the Control Room remains the place for that.

## Open items for the Architect

1. Decision 1: `line_files` only (recommended) or also `lines_dir`.
2. Decision 2: interactive gates in the CLI plus `--decisions` file (recommended).
3. Decision 3b/3c: plain placeholders and a JSON Schema subset (recommended), or Jinja and full
   JSON Schema.
4. Decision 5: computed per-station prompt bytes (recommended) or a line-level value; whether
   `max_tokens` is required on prompt agents (recommended).
5. Decision 6: answers file plus generic simulator (recommended).
6. Decision 7: allow a handlers file without a pack (recommended).
7. Decision 8: `builtin.document_reader` in core (recommended), after ADR 0026 step 2.
