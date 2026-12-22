# ADR 0031 — A connector contract: approved results leave a run, and only those

- Status: **Accepted** (2026-12-22) by the Architect, with all ten recommendations (see "Architect
  decisions"). Proposed and revised the same day after the second-model review (see "Review").
  **First slice implemented** on 2026-12-22 (decision 10), see "Implementation notes".
- Date: 2026-12-22
- Depends on: ADR 0002 (gates, audit), ADR 0009 (gates bind what side effects act on), ADR 0013
  (run state, restart), ADR 0019 (compatibility rules, contract suites), ADR 0021 (secrets),
  ADR 0026 (run inputs, untrusted content), ADR 0027 (hashes a decision must bind), ADR 0028
  (YAML lines, built-in handlers), ADR 0029 (host-only configuration, address guard)
- Amends: ADR 0002 decision 5 ("Tools via MCP"), ADR 0028 decision 7 ("No built-in
  tool writes or calls out in the beta") and principle 6 of [AGENTS.md](../../AGENTS.md)
- Numbering: 0030 is reserved for retention and deletion of documents, the open item of ADR 0026
  (decision 10). It is not written yet.

## Context

What the code does today, checked on `main` at `eb5a092`:

- **An approved result does not leave the run.** The Control Room's API returns artifact content
  only while a gate is open (`server/room.py`, `gate_detail`). When the run ends, the timeline
  and the report stay, without the document people approved.
- **A YAML-only line cannot save anything.** Both built-ins only read. A write needs a Python
  handlers file or a pack (ADR 0028, decision 7).
- **There is no connector interface.** `Handler` is a function seam. `side_effect` is declared by
  the line author (threat model, item 9), and nothing outside the line confirms it.
- **The gate rule is narrower than it is often told.** `LineDef._check_side_effects` requires a
  gate only when a `write` or `external` station depends on AI output. A line with two tools,
  `read` then `send` (`external`), and no gate loads today (run on 2026-12-22).
  [Guarantees](../guarantees.md) describes this correctly. It is acceptable for tools that write
  to local outboxes. It is not for a connector to a real system.
- **A tool that prepares a document between an agent and its gate is refused.** For `agent → render →
  gate(render) → write` the loader answers that the write "depends on AI output of 'agent' that no
  earlier gate reviews" (run on 2026-12-22; relaxing this is ADR 0005, Deferred). So a gate cannot
  show the final document just by adding a rendering station: the exact bytes have to reach the
  gate another way (decision 4).

## Decision in short

1. One Magister contract for connectors. Native adapters first; MCP is one adapter, later.
2. The host's configuration decides which connector exists, what it may do, where, and for which
   lines. A line can only name one.
3. A connector write always has a human gate before it, with or without AI in the path.
4. The gate shows the exact bytes and the destination. The approval binds them by hash, and the
   engine writes those bytes or nothing.
5. A write never overwrites and is safe to repeat.
6. First slice: a folder adapter that saves an approved result from a YAML-only line.

## Decisions

### 1. One contract, small adapters, checks in the engine

```python
class Connector(Protocol):  # sketch; the final names belong to the implementation PR
    kind: str  # "folder"; later "sharepoint", "mcp", ...

    def target(self) -> str: ...  # stable description of the destination, hashed
    def check(self) -> None: ...  # reachable and safe, or ConnectorError
    def put(self, write: ApprovedWrite) -> Receipt: ...
```

- `ApprovedWrite` holds a file name, the bytes, their SHA-256 and the idempotency key. Only the
  engine builds it. An adapter receives no run, artifact, prompt or gate.
- `Receipt.outcome` is `created` or `already_present`. Everything else is a `ConnectorError` with
  a code from a fixed list (decision 8) and a certainty: `not_written` or `unknown`.
- The engine does the rest, the same way for every adapter: permissions, the gate, the hash,
  Andon, limits, audit. An adapter written in a hurry cannot forget one of them.
- **Station code never touches a connector.** A connector station is run by the engine itself,
  as a master station is (ADR 0025). The engine does not look in the handler table for it, so a
  pack or handlers file that registers the same name changes nothing. `StationContext` does not
  carry a connector.
- Reading (`list`, `fetch`), time limits and declared capabilities join the contract with the first
  adapter that needs them (decision 11). A local folder does not.

**Native first, MCP as an adapter.** MCP helps most when a model chooses which tool to call. In
Magister the line chooses, and agents have no tools on purpose (ADR 0026, decision 5b). The gate,
the hash binding, idempotency and the audit record have to be ours whatever the transport. An MCP
adapter gets its own ADR when a real system needs it, with at least these rules: tools
allow-listed by name in the host configuration; each tool's full definition pinned by hash, and
the connector stops if it changes; no tool description ever reaches a model; a server's labels
(such as "read-only") are displayed and never trusted; requests from the server (sampling, more
input) refused.

### 2. Only the host configures connectors

A `connectors:` section in the server config, like `hooks:`. Without it nothing changes.

- The host fixes, per connector: kind, the write destination, the label people see, **which line
  keys may use it**, and the size limit. A key and its `_live` variant are two entries, and **one
  connector cannot list both a simulated and a live key**: the server refuses to start. Since two
  connectors cannot share a folder (decision 9), made-up text never lands among real results.
- A line names a connector and how to present the result. It cannot give a path, a host, a
  credential or a limit; such keys do not exist (`extra="forbid"`).
- The server refuses to start when a hosted line names a connector that is missing, has no write
  destination, or does not list that line.
- A line key and its `_live` variant share the same line name, and the engine sees only the name.
  So the host hands each run, at start and again at restore, **only the connectors granted to its
  key**; the engine refuses a line that names any other.
- **Any handler is still trusted code.** A Python handler can open the same folder by itself.
  This ADR governs connectors, not Python that whoever installs a pack chose to trust
  ([Guarantees](../guarantees.md), "Not enforced today", item 1).

### 3. A gate always comes before a connector write

A connector station is a `tool` with `side_effect: external`, `handler: builtin.save` and a
`save:` block. When the line loads, it is refused unless:

- it has exactly one input, a station that **an earlier gate reviews directly**. This holds with
  or without AI in the path;
- that input is not a master (its bundle names other artifacts by reference, so the bytes would
  not show the content);
- it is the **last station** of the line, and the only connector station. After a save, a later
  rejection or failure would end as "rejected" or "failed" a run whose result is already out;
- `separation_of_duties` is true for the line. A line that turns it off cannot use a connector;
- the block and the handler appear together, on the same station; no other handler can carry it.

`_check_side_effects` and every other rule keep applying on top. The new rule looks only at
stations with a `save:` block, which no line has today. `save` joins `_OPTIONAL_FIELDS`, so it is
left out of the fingerprint when unset: **no existing line, fingerprint or chain changes.**

When a run starts, the engine also refuses a line with a connector station if:

- the run is a demo run or its people are simulated: a scripted person is not a person. A server
  with `--demo` does not start with a `connectors:` section;
- the engine has no directory of principals or no audit key: "a person approved this" would then
  rest on what the caller says.

The last point excludes `magister run`, whose identities are self-asserted and whose decisions may
come from a file. `magister check` accepts such a line; `magister run` refuses it and says why. To
try one without a real model, use a normal local server with two people and the simulated key.

### 4. The gate shows the exact bytes, and the approval binds them

This is the core of the ADR. An artifact is JSON and a person wants a document. If the document
were made after the approval, nobody would have approved the document.

1. **At the gate, before asking.** When a gate opens, the engine prepares every write whose source
   that gate reviews: it renders the artifact with a fixed built-in renderer and computes the file
   name. It computes `write_sha256 = sha256(canonical_json({station, connector, target_mac, name,
   format, renderer, content_sha256, bytes}))`. `gate.requested` records that object as `writes`,
   without the content. `target_mac` is an HMAC of the destination (decision 7).
2. **On the page.** The gate page shows, in full and as plain text: "After approval this will be
   saved in *label* as *name*", then the content. The page computes the SHA-256 of
   what it shows before it enables the button, as it does for artifacts (ADR 0009). If the content
   cannot be shown in full, it cannot be approved.
3. **In the decision.** An approval at such a gate must carry `seen_sha256` and
   `seen_writes_sha256` (station to `write_sha256`), in the Python API too. A missing or different
   value is refused before anything changes, as with `seen_evaluation_sha256` (ADR 0027).
   `gate.decided` records it.
4. **At the write.** The engine renders again from the approved artifact, recomputes
   `write_sha256`, and requires that it equals the value in **the last decision of that gate in the
   run's chain**, that this decision is `approve`, and that a human took it who neither started the
   run nor edited the artifact being written. Any difference (new renderer, moved folder, altered
   artifact) means no write.

Three rules close gaps in how edits work today:

- An `edit` approves the artifacts that were *not* edited (`Engine.decide`). It never approves a
  write. After an edit the gate opens again and still lists the write, even when its source was not
  the artifact edited. Only an `approve` on that request counts.
- **Nobody approves a write of an artifact they edited, whichever request it is on.** Today's check
  looks only at the artifacts under review in the current request. With two artifacts: Ann edits
  both; Bob edits the first again, which approves Ann's second as it is; the gate opens with the
  first only, and Ann may approve (reproduced on the engine, 2026-12-22). For a write that would
  make Ann the only approver of her own text. So the check covers the source of the write;
  a third person, or a rejection, is needed in that case.
- If a write cannot be prepared (too large, wrong shape after an edit), the request says so with a
  code, and `approve` is refused. `edit` and `reject` still work.

**Rendering.** One format in the first slice, Markdown (`md/1`): a pure function of the artifact,
with its version in the line fingerprint.

- **Shape.** The artifact is one flat object. A value is text, a number, a boolean, or a list of
  those. A nested object, a list inside a list or a null is refused (`unsupported_shape`): when the
  line loads if a prompt agent's schema allows it, otherwise at the gate. Field names match
  `[A-Za-z][A-Za-z0-9_]{0,63}`, and are escaped as well.
- **Layout.** A heading per field (underscores become spaces), a paragraph for text, a list for a
  list. Numbers are written as in the canonical JSON, booleans as `true` and `false`, and an optional
  field that is absent as `(not given)`. `fields:` gives the order and must name every field,
  so nothing is dropped in silence; without it the order is alphabetical (that of the canonical
  JSON).
- **Escaping.** All Markdown punctuation, `<` and `&` are escaped, and leading spaces and tabs on a
  line are removed (they could start a code block). Text from a document cannot become a heading, a
  link, an image or HTML. A bare web address stays visible text, although a viewer may make it
  clickable.
- **Characters.** CRLF becomes LF. Every other character that a screen may hide or treat as a line
  break is written visibly, as `[U+202E]`: C0 and C1 controls except LF and tab, a lone CR,
  U+2028, U+2029, bidirectional controls, zero-width and tag characters. A lone surrogate is
  refused. Some scripts and emoji that need joiners will look different; that is the price for now.
- **Last line.** When an AI station is behind the result, a rule and a fixed sentence end the file
  (Architect decision 8).
- **Bytes.** UTF-8, LF line ends, no BOM, on every platform.

A property test parses the output with an independent CommonMark parser (a test dependency) for
generated and hostile values. The document must contain exactly the headings, paragraphs and lists
that the layout prescribes, no other node, and the same text after the replacements above.

**The file name carries no data.** It is `<save.name>-<first 16 hex digits of the content's
SHA-256>.md`. `save.name` is a literal in the line, `[a-z][a-z0-9-]{0,39}`, default: the line
name with hyphens. No text from a document or a model can reach a path.

### 5. Never overwrite; repeating is safe

- Idempotency key: `sha256(canonical_json({connector, name, content_sha256}))`. The run id is left
  out on purpose: two runs that approve the same bytes give one file.
- Nothing at that name: write it, `created`. The same bytes already there: `already_present`,
  a success. Anything else there: refused, `conflict`. There is no overwrite option.
- Two writers at once: one creates, the other finds the file and compares.
- An adapter for a remote system must ask for "create only if absent" explicitly and prove it in
  the contract suite; it must not rely on the service's default.

A run started again with a real model may well produce different text, therefore a second file.
Idempotency prevents a duplicate of the *same approved bytes*, not two approved versions.

### 6. Failure, crash and restart

The order inside a connector station: state saved with the executing marker (ADR 0013) →
`station.started` → checks of decision 4 → Andon check → `connector.intent` → `put` →
`connector.called` → a receipt artifact → `station.finished`. If `connector.intent` cannot be
written, nothing is called.

| What happens | Result |
|---|---|
| `not_written`: it is certain that nothing was written (folder missing, disk full, conflict) | `connector.called` with the code. The engine pulls the run's Andon (`connector_write_failed`) and the run rests: its state is saved **without** the executing marker. A manager fixes the cause and releases; the station tries again with the same bytes and the same approval |
| The server restarts while that Andon is pulled | The run is restored, still stopped, and the release works as above. The folder's identity is taken again at startup |
| `unknown`: the outcome could not be confirmed | Andon with reason `connector_write_unknown`, and the saved state **keeps** the marker. While the server runs, a release tries again: it finds the file, creates it or reports a conflict. After a restart it is treated as a crash during the write, below |
| `verify_failed`, one kind of `unknown`: the final file, read back, is not what was written | A wrong file sits under the final name, so every retry is a `conflict`. Magister does not delete it: it cannot know whose it is. The page shows the file name, the expected SHA-256 and this instruction: look at the file, move it away, then release |
| Third failed attempt | The run ends as failed |
| The process dies before `connector.intent` | At restore the run ends as failed (`station.interrupted`, ADR 0013). Nothing was written |
| The process dies between intent and saved outcome | At restore the engine adds `connector.unresolved` and the run ends as failed. The page says which file name and SHA-256 to look for. If the chain holds a `connector.called`, the page shows it; otherwise the outcome is unknown. Never retried by itself |
| The process dies after `gate.decided` and before the next state save | The run ends as failed: the chain is ahead of the saved state (ADR 0013, decision 10.4). Nothing was written |
| The process dies after that save and before `station.started` | The run is restored behind the `restarted` Andon. A manager releases it, and decision 4 is checked again from the chain |
| The Andon is pulled before the write | No call |
| The Andon is pulled during the write | The call is not undone. Its outcome is recorded and the station finishes; the run then halts |

The second row uses what the engine already does: a stop raised inside a station is saved without
the marker. Tried on `eb5a092` with a stand-in tool that pulls the Andon on its first call: after a
restart the run came back stopped, and a release completed it. The two rows about a crash after the
decision and during a station were also reproduced; both end the run. Keeping the marker after
`unknown` is new code.

There is no automatic retry in the first slice. The Andon is used for a failed write because
ending the run would throw away a result that people already approved and paid for. No new
approval is needed: the bytes and the destination are the approved ones, or the write is refused.

**Budget.** A connector station makes no model call and a folder costs nothing. The first adapter
for a paid service must bring its cost into the line's worst case (ADR 0024).

### 7. Audit

In the run's own chain, only for lines with a connector station:

| Record | Fields |
|---|---|
| `run.started` (extra key `connectors`) | per connector: name, kind, `target_mac` |
| `gate.requested` (extra key `writes`) | decision 4's objects, or the code that says why one could not be prepared |
| `gate.decided` (extra key `seen_writes_sha256`) | station to `write_sha256` |
| `connector.intent` | `station`, `connector`, `attempt`, `name`, `content_sha256`, `bytes`, `write_sha256`, `key`, `gate_request`, `identity` |
| `connector.called` | `station`, `connector`, `attempt`, `key`, `outcome` (`created`, `already_present`, `not_written`, `unknown`), `code`, `elapsed_ms` |
| `connector.unresolved` | written at restore, or at once when the outcome cannot be recorded: `station`, `connector`, `key`, `name`, `content_sha256` |

- `connector.called` replaces the `tool.call` record that ADR 0002 planned and nobody built.
- The folder's path is not recorded, because paths often hold names of people or customers. The
  chain has the connector's name and `target_mac`: an HMAC-SHA256 of kind and resolved path, with the
  audit key and its own domain prefix. It shows that the destination did not change, and nobody
  without the key can test a guessed path against it. If the key changes, a pending approval no
  longer matches and the write is refused.
- `gate.requested.writes` is part of the pending gate, so it is also part of the saved run state:
  a new state format with a migration (ADR 0013, decision 9), cross-checked with the chain.
- Existing record types do not change, and new keys appear only on these lines.

### 8. Identity, secrets and errors

- Each connector has its own identity. The folder adapter uses the operating-system account of the
  server; `identity` says `os_account`, not the account's name. Later adapters use an application
  identity, one for reading and one for writing where the system allows it, never a colleague's
  session.
- A secret is a **name** resolved by a `SecretsProvider` (ADR 0021) and reaches the adapter as a
  `Secret`. The server does not start if it is missing.
- Errors are codes from a fixed list: `target_missing`, `target_unsafe`, `target_changed`,
  `not_approved`, `permission_denied`, `conflict`, `too_large`, `no_space`,
  `unsupported_shape`, `verify_failed`, `internal`. The text of an exception is never copied: an
  `OSError` contains the path, and a remote error can contain content. This applies to the chain
  (`station.failed.error` included), logs, spans and API answers.
- Network adapters reuse the ADR 0029 rules: exact host allow-list, HTTPS only, every resolved
  address checked, no redirects unless an adapter's ADR allows one.

### 9. Folder adapter: path safety

**The folder**, checked at startup and before each write:

- an absolute path to an existing directory; Magister never creates it;
- no component is a symbolic link or a junction. On Windows the test is the *name surrogate* bit
  of the reparse tag, not `os.path.islink`, which answers `False` for a junction (checked on
  Windows 11). Cloud-file tags do not carry that bit, so a synchronised folder is not refused for
  this reason;
- not a drive or filesystem root; not equal to, inside or containing the workspace, the database,
  the server config, a line file or a secrets folder; not overlapping another connector's folder.
  These comparisons use the resolved path (`os.path.realpath`) and the identity of the folder and of
  each of its parents, never the text in the configuration. On Windows a different case, an 8.3 short
  name and a `subst` drive all resolved to the same path and identity (checked on 2026-12-22);
- local. UNC paths (`\\server\share`), device paths (`\\?\`, `\\.\`) and mapped network drives
  are refused in the first slice: exclusive creation, flushing and time limits have to be proven
  there first (Architect decision 4). The rule applies to the resolved path too, because a `subst`
  drive reports itself as a local disk;
- its identity (device and file index) is taken at startup. If it changes while the server runs,
  the code is `target_changed`. A folder deleted and created again is another folder: the server has
  to be restarted, and the page and `connectors check` say so. Runs stopped by that failure survive
  the restart (decision 6);
- on Windows the server keeps a handle on the folder open without delete sharing. While it is
  open, renaming or removing the folder, or renaming its parent, is refused, and files can still be
  created and renamed inside it (checked on 2026-12-22 on NTFS). On POSIX the open directory
  descriptor keeps writes in the original folder.

**The file.** The name is built by the engine (decision 4). The adapter still checks it against a
strict pattern and refuses separators, `..`, `:` (alternate data streams), trailing dots or spaces
and Windows reserved names, and a full path too long for the platform.

**The write.** Create a temporary file in the same folder with a random name and exclusive
creation; write; flush to disk; give it the final name **without replacing**; read the final file
back and compare the SHA-256.

- On Windows `os.rename` refuses an existing name; on POSIX it replaces it, so there the step is
  `os.link` and then removing the temporary file, relative to an open directory descriptor and
  without following links. A folder that supports neither is refused by `check`. On Windows both
  calls refused an existing file, and of 20 concurrent renames to one name one won (checked on
  2026-12-22 on NTFS; POSIX is to be proven in CI).
- So the final name never holds a partial file. A crash can leave a `.magister-*.tmp` with
  approved bytes; `magister connectors check` lists them and a person removes them.
- An existing file is compared only if it is a regular file of the expected size, opened without
  following links.
- A local write has no deadline: the operating system does not let one interrupt it. The elapsed
  time is recorded.

**Stated limits.** Anyone who can write in the folder can put any file there: a file in it is an
approved result only if its SHA-256 is in a verified chain. Whoever can replace the folder's
parent, or runs as the server's account, can redirect or change files. On Windows, where Python has
no directory-relative open, the handle above closes the simple swaps, not every one. The host must
keep that folder's parent under its control.

**Size.** `max_write_bytes`, 64 KiB by default, 256 KiB at most: what a person can read in full on
the page. Larger is refused, never cut.

### 10. First slice

**In:** the write contract, one connector station per line, the gate preview
and binding, the folder adapter, the contract suite, `magister connectors check --config FILE`.
**Out:** reading, remote systems, MCP, other formats (JSON included), nested results, names taken
from content, network folders, costs per call, time limits.

The host, in the server config:

```yaml
connectors:
  results:                              # the name a line uses: [a-z][a-z0-9_]{0,39}
    kind: folder
    label: Approved document briefs     # shown at the gate; the path is not
    write: 'D:\Magister\approved'       # absolute, already existing
    lines: [document_brief]             # required; real results need another connector
    max_write_bytes: 65536              # optional
line_files:
  - {file: document-brief.line.yaml}
```

The line, complete, with no Python. **It does not load today**; without its last station it does
(`magister check`, 2026-12-22).

```yaml
name: document_brief
version: 1
budget_usd: 0.5
max_tokens: 1500
run_inputs: {max_files: 1, max_extracted_bytes: 65536, intake_station: intake}
stations:
  - id: intake
    kind: tool
    side_effect: read
    handler: builtin.document_reader

  - id: brief
    kind: agent
    handler: builtin.prompt_agent
    inputs: [intake]
    prompt:
      system: You prepare short briefs of documents for a small team.
      instructions: |
        Read the document in the section "document" and fill in the brief.
        Write "not stated" when the document does not say it.
      data:
        document: inputs.intake.document.text
      output: brief
      output_schema:
        type: object
        properties:
          title: {type: string, maxLength: 120}
          summary: {type: string, maxLength: 1500}
          open_points: {type: array, maxItems: 10, items: {type: string, maxLength: 300}}
        required: [title, summary, open_points]

  - id: brief_review
    kind: gate
    reviews: [brief]
    on_reject: brief

  - id: save                            # new: saves what brief_review approved
    kind: tool
    side_effect: external
    handler: builtin.save
    inputs: [brief]
    save:
      to: results                       # a connector the host configured
      artifact: brief                   # the artifact of the input station
      name: document-brief              # optional prefix, a literal
      fields: [title, summary, open_points]
```

**Accepted when:**

1. On a normal local server with two people and simulated answers, this line saves the file, and
   the file's bytes have the SHA-256 in `gate.decided`'s bound write, `connector.intent` and the
   receipt.
2. Without the gate, with a gate that reviews another station, with any station after the save, or
   with `separation_of_duties: false`, the line does not load. This holds also when every station
   is a tool.
3. A line not listed by the connector, or naming an unknown one, stops the server with a message
   that names both. So does a connector that lists a simulated and a live key.
4. The starter cannot approve, and nobody can approve a write of what they edited (the two-edit
   case included). An approval without `seen_writes_sha256`, or with a wrong one, is
   refused. After an edit the write needs a second person's `approve`.
5. Two runs approving the same bytes leave one file. A different file with that name is never
   touched.
6. Killing the server at each step of decision 6's order never leaves a partial file under the
   final name, never repeats a write by itself, and leaves a chain that says what is known.
7. With the Andon pulled, no adapter is called. After a failed write, a release completes the save
   without a new approval, **also when the server was
   restarted in between**. On POSIX the test removes the folder, approves, creates it again,
   restarts and releases. On Windows the server's handle prevents the removal, so the test
   denies the write permission and then gives it back.
8. Every existing golden chain and line fingerprint is byte-identical, and `engine.py` behaves the
   same for lines without `save:`.
9. No path, secret or exception text appears in the chain, logs, spans or API answers in any
   failure test.
10. The contract suite passes for the folder adapter on Windows and Linux, and for an in-memory
    fake written to the contract.
11. The property test of decision 4 passes with an independent CommonMark parser.
12. A page for colleagues (EN and IT) goes from a YAML line to a saved file.

### 11. Later slices, each on real demand

1. **Reading at start.** The starter picks a file from an area instead of uploading it. The server
   fetches it through the readers of ADR 0026 and freezes it as a run input, with the source
   version in the manifest. No agent reads anything during a run.
2. **SharePoint**, through Microsoft Graph with an application identity limited to one site.
3. **MCP adapter**, with its own ADR (decision 1).

## The contract suite (ADR 0019, rule 7)

`tests/contracts/test_connector.py`, against the Protocol, parametrised by implementation:

1. a write to an empty target is `created` and reads back with the same SHA-256;
2. the same write again is `already_present`; different bytes under that name are `conflict` and
   the old file is intact;
3. of two concurrent identical writes one is `created` and one `already_present`; of two different
   ones exactly one wins;
4. bytes over the limit are refused, never cut;
5. unsafe names are refused; for folders, links, junctions, reserved names, streams, UNC and device
   paths too;
6. an interruption injected at every step leaves either no final file or the complete one, and
   repeating the write converges;
7. every failure is a code with a certainty; planted secrets, paths and content never appear in the
   error, its `repr`, a log or a span;
8. a target that changed after startup is refused;
9. a missing or read-only target fails `check` and `put` with `not_written`;
10. a wrong file under the final name is reported, never deleted or replaced.

Engine tests with a fake adapter cover gate, binding, Andon, audit and restore. The interface is
called swappable only when the folder adapter and the independent fake both pass.

## Attacks on this design

After writing the decisions above, the author attacked them, reading `Engine.decide`, the loader and
the restore code, for ways a line author, a hostile document or a crash could write something no
person approved. "Fixed" marks what that round changed in the text. It is a self-review on paper: the
second-model review is in the next section, and each row becomes a test.

| Attack | Answer | Fixed |
|---|---|---|
| After two edits in a row, the editor of an artifact is the only person who approves its write | The editor check covers the source of the write | yes |
| The simulated variant of a line uses a connector granted to its live variant: the engine sees one line name for both | The host hands each run only the connectors granted to its key | yes |
| A gate placed after the save rejects a result that is already out | The save is the last station | yes |
| The page shows other content than what the hash covers | The page hashes what it displays before it enables the button | yes |
| Platform line ends make the saved bytes differ from the approved ones | Byte format fixed, no text mode | yes |
| Someone drops a file in the folder and calls it approved | Stated limit: only a hash in a verified chain proves it | yes |
| An edit of artifact A approves B, which nobody chose to approve | Only an `approve` that lists the write counts | no |
| A document hides text that shows up only in the file | The gate shows the final bytes, with invisible characters made visible | no |
| A document or a model steers the path or the name | No data in the name; the host gives the folder | no |
| Text becomes active in the file (HTML, remote image, link) | The renderer escapes everything | no |
| The rendering changes after the approval | The hash covers the renderer's version and the final bytes | no |
| A scripted person approves in a demo, or a decisions file does in the CLI | Refused at start | no |
| A line author picks another team's connector | `lines:` is required, per connector | no |
| A line declares `read`, or has no gate because "there is no AI" | Refused at load | no |
| A pack registers its own `builtin.save` | The handler table is not consulted | no |
| The folder is moved, or replaced by a junction, after the approval | `target_mac` in the approval; link and identity checks before the write | no |
| An old approval is reused after the station ran again | Both the hash and "last decision of that gate" must match | no |
| The saved state is edited to add an approval | The approval is read from the run's chain, authenticated with the audit key | no |
| A crash is used to write twice, or half a file | No replacement, no partial final file, no automatic repeat | no |
| Someone puts a file, a link or a temporary file there first | `conflict`, refused; temporary names are random and exclusive | no |

**What remains possible:** a reviewer who approves without reading; a reviewer who rejects with a
note that dictates the text, and then approves what the agent wrote from it (the engine treats only
an `edit` as authorship; the note is in the chain, so an auditor can see it, and a line that needs
more can ask for a second gate with another person); an API client that sends back
the hashes without showing the content; trusted Python code that writes by itself; whoever
controls the server's account, the audit key, the folder or its parent; someone who changes a file
after it was saved (the chain shows it, nothing prevents it). Two colluding people can approve
anything.

## Review

A second model reviewed the first version on 2026-12-22. It found no unapproved write, overwrite or
path escape, one blocking gap and ten smaller points. Each was checked before the text changed.

- **Blocking, fixed:** the text did not say that a run stopped by a failed write survives a restart,
  while a recreated folder needs one. The review expected ADR 0013 to end such a run. With the
  engine's present way of stopping inside a station it does not (tried, see decision 6); the text
  now requires it, and acceptance criterion 7 tests it.
- **Accepted:** dictated text in "What remains possible"; nothing after a save; the exact `md/1`
  rules and a property test; Windows path comparison and the folder handle; what to do after
  `verify_failed`; `target_mac` instead of a plain hash; no simulated and live keys on one connector;
  the corrected row on a crash after the decision; a smaller first slice; a neutral example.
- **Different from the suggestion:** field names are restricted, not only escaped. After an `unknown`
  outcome the saved state keeps the marker: only certain failures survive a restart.

## Alternatives rejected

- **MCP as the foundation.** The guarantees above would still be ours to write, plus a protocol
  and third-party servers in the data path of the very first connector.
- **Only native adapters, never MCP.** Every system not covered would need our code.
- **Leave it outside Magister:** copy by hand, or a download button. A download is useful and does
  not conflict, but the audit would end before the result leaves, and nothing would tie the file to
  the approval.
- **Send the result in the completion webhook.** ADR 0029 keeps content out of notifications.
- **Apply the stricter gate rule to every `write` and `external` tool.** Safer, but it could refuse
  lines that load today. It can be proposed separately, with a deprecation (ADR 0019, rule 3).
- **An ordinary handler for `builtin.save`.** It could not see the approval or write the intent
  record, and another handler could take its place.
- **Render in a station before the gate.** The loader refuses it today, and allowing it means
  relaxing the ancestor check (ADR 0005). Two gates would work, and people would stop reading the
  second.
- **Bind only the artifact's hash and render afterwards.** The person would approve JSON and get a
  document that nobody saw.
- **Overwrite, or add a version number to the name.** The first destroys data; the second hides
  duplicates and makes a retry create another file.
- **Several saves in one line, a JSON format, nested results.** Useful, and nothing in the design
  prevents them; left out so that one person can build and maintain the first slice.
- **Resume an interrupted write automatically.** It would be safe for a folder, but it is an
  exception to ADR 0013 and depends on every adapter being right (Architect decision 3).

## Compatibility

- Additive: an optional `save:` block, an optional config section, new record types, extra keys
  only on lines that use a connector. Existing lines, chains and API clients are unchanged.
- A run-state format bump with a migration from the previous one.
- A Magister older than this ADR refuses a line with `save:` (unknown field) instead of ignoring it.
- The renderer version is in the fingerprint: a new layout is a new line fingerprint.

## Consequences

- A colleague can go from a document to an approved file without Python.
- A gate that leads to a connector is stricter than the others: two hashes are required, also from
  the Python API.
- The core gains file-writing code. It has to be small, and reviewed by a second model.
- **Copies leave Magister's control.** Retention and deletion of what is saved belong to whoever
  owns the folder. ADR 0030 has to say so. Until it is decided, the rule of ADR 0026 stands:
  synthetic documents, or the owner's own.
- For the AI Act mapping: the feature supports human oversight and record-keeping (Articles 14 and
  12). It is not a compliance claim, and it needs legal review like the rest of the
  [mapping](../ai-act.md).

## Production gap (ADR 0019, rule 6)

- **Area:** 8, connectors, of [production readiness](../production-readiness.md); it touches 5
  (secrets).
- **Still missing after the first slice:** any remote system, reading, network folders, an
  application identity, an MCP client, metrics and alerts on failed writes, retention.
- **Rules:** 1 yes (state format with a migration), 2 yes (line version; Markdown is for people, so
  it has no format identifier), 3 yes (additive), 4 yes (secrets by name), 5 not affected, 7 yes
  (suite plus an independent fake).
- On acceptance, criterion (a) of area 8 ("one MCP client in the core") should be split: contract
  first, MCP adapter later. This PR does not change it.

## Predictions, written before the work

1. The first slice takes at most 4 agent-session days, review included. **Beyond 8 we stop and
   reduce it.**
2. No golden chain changes. If one does, the design is wrong, not the golden file.
3. The gate preview and its binding cost more than the folder adapter.
4. The second-model review finds at least one way past the rules that is not in the table above.
   *Outcome: not confirmed as written. It found a way to lose an approved result and one to dictate a
   text, not a write that nobody approved.*
5. Among the first users, "I had to copy the result by hand" is among the first three complaints. If
   nobody says it, further connectors lose priority.

## Implementation notes (first slice, 2026-12-22)

Where the text above left a choice, or the code does it another way. None of these allows a write
that the decisions refuse.

- **Editors (decision 4).** "An artifact they edited" is read strictly: everyone who edited the
  current text, or a version it was edited from, is refused, not only the last editor. Otherwise Ann
  writes the text, Bob changes a comma, and Ann approves her own words.
- **The marker after `unknown` (decision 6).** The saved state does not keep it. At restore the
  engine reads the chain: an `unknown` outcome that no later success settled ends the run, as the
  table says. This rests on the chain instead of on the state, so it holds only for what the chain
  could record: see the next note. An earlier `unknown` counts also when a later attempt ended as
  `not_written`.
- **The audit store fails during a write** (not in decision 6; found by the second-model review of the
  code). When the engine cannot record what happened after `connector.intent`, the run fails in
  memory, its chain is left open, and its saved state is **kept** with the marker. The chain is never
  closed without `connector.unresolved`, except when the outcome is already in it. The next restore
  adds that record and closes the chain; if the store fails again, the one after does. Nothing is
  written again. Until then the page says that the save is not confirmed. This needs a run-state store
  (`persist_runs`): without one, no restore runs, the chain stays open at `connector.intent`, and the
  page still says that the save is not confirmed.
- **`connector.called` without `connector.intent`** (decision 7) means that the engine refused
  before calling the adapter (`target_changed`, `not_approved`); its `key` is null. It counts as one
  of the three attempts.
- **A crash right after a recorded `created`** also ends with `connector.unresolved`, because the
  saved state does not reflect the write. The page then asks a person to look, although the chain
  already says that the file was created.
- **Empty values** are written as `(empty)`. Spaces at the end of a line are removed too: two of
  them are a line break in Markdown.
- **An unusable folder stops the start** (decision 9): the runs saved in the database wait for a
  start that works.
- **Mounted network shares on Linux and macOS are not recognised**: decision 9 names only the Windows
  forms. It is a stated limit in the [guide](../save-results.md).
- **A source rejected and not produced again** (a gate whose `on_reject` comes after it) is listed
  with the code `not_approved`: that gate cannot approve the write.

## Not verified

- No connector exists and no MCP server was tried. The statements about MCP come from design
  reasoning; an MCP ADR must check them against the specification of its day.
- Folders synchronised by OneDrive, "online only" files, network shares, and antivirus software that
  locks or changes a new file.
- The behaviour of decision 6 is a design, except for the rows it says were tried with a stand-in
  tool. The primitives in decision 9 were run on Windows only.
- That mapped network drives resolve to a UNC path, and that the folder handle does not disturb
  synchronisation or backup software.

## Architect decisions

The Architect accepted all ten recommendations on 2026-12-22 ("Sì, tutte").

1. **The gate shows and binds the exact bytes** (decision 4). Without it "a person approved this
   file" would not be true.
2. **File names carry no data** in the first slice. An approved name taken from the content can come
   later, if people ask.
3. **A crash during a write ends the run** and tells the person what to look for, in line with
   ADR 0013. The same holds for an unconfirmed outcome followed by a restart. Letting a manager
   resume the same write would be a small later ADR, if it happens in practice.
4. **Local folders only** in the first slice. If the first users keep results only on a share,
   exclusive creation has to be proven there first.
5. **`magister run` and demo mode refuse connector lines**: those approvals do not come from
   identified people.
6. **Simulated runs may save** when the host lists the simulated key, always through a separate
   connector and folder, enforced by the server (decision 2).
7. **A failed write pulls the Andon, and a manager may retry**, up to 3 attempts, without a new
   approval. Failures where it is certain that nothing was written also survive a restart.
8. **A fixed last line in the Markdown file** when an AI station is behind it: "Prepared with AI
   assistance and approved by a person." Constant text with no names or run id, shown in the preview
   and covered by the hash. The wording is subject to legal review.
9. **Principle 6 of AGENTS.md** is reworded as in this PR.
10. **The first slice may ship before ADR 0030 (retention)**, with synthetic documents only. Real
    documents wait for ADR 0030.
