# Save approved results

[Italiano](save-results.it.md)

A line written only in YAML can save its approved result as a Markdown file in a folder.
A second person approves exactly the text that is saved. Design and decisions:
[ADR 0031](adr/0031-connector-contract.md).

> Beta. Use synthetic documents or your own: retention and deletion of what is saved are not
> decided yet, and belong to whoever owns the folder.

## Try it in five minutes

You need the Control Room with two people: one starts the run, the other approves. Set it up
first ([Control Room](control-room.md#run-it)); a person with the `manager` role and one with
`validator` are enough.

1. **Create the folder.** Magister never creates it.

   ```powershell
   New-Item -ItemType Directory D:\Magister\approved
   ```

2. **Tell the server about it**, in `server.yaml`:

   ```yaml
   workspace_dir: ./runs
   persist_runs: true                  # an approved result survives a restart
   connectors:
     results:                          # the name a line uses
       kind: folder
       label: Approved document briefs # what people see; the path is never shown
       write: 'D:\Magister\approved'   # an absolute path that already exists
       lines: [document_brief]         # only these lines may use it
       # max_write_bytes: 65536        # optional, at most 262144
   line_files:
     - file: examples/document-brief/document-brief.line.yaml
       answers: examples/document-brief/document-brief.answers.yaml
   ```

   Paths in `line_files` are relative to `server.yaml`.

3. **Check the folder.** This writes an empty file and removes it.

   ```powershell
   magister connectors check --config server.yaml
   ```

4. **Start the server**, sign in as the first person, choose *Document brief* and upload
   [library-hours.md](../examples/document-brief/library-hours.md), a synthetic document.

5. **Sign in as the second person** and open the gate. The section *The file this approval saves*
   shows the destination, the file name and the whole text. Press **Approve and save**.

The run page then says that the file was saved, with its name and SHA-256.

## The part of the line that saves

```yaml
  - id: brief_review
    kind: gate
    reviews: [brief]
    on_reject: brief

  - id: save
    kind: tool
    side_effect: external
    handler: builtin.save
    inputs: [brief]
    save:
      to: results                          # a connector the host configured
      artifact: brief                      # what the input station releases
      name: document-brief                 # optional start of the file name
      fields: [title, summary, open_points] # optional order; it must name every field
```

`magister check` loads the line and refuses it when:

- no gate reviews the station that `save` reads. This also holds for a line without AI;
- `save` is not the last station, or there are two;
- the line sets `separation_of_duties: false`;
- the answer schema is nested. The first version saves texts, numbers, booleans and lists of those.

A line can only name a connector. The folder, the limit and the lines allowed are in the server's
configuration, which a line cannot change.

`magister run` refuses a line that saves: on the command line people state who they are
themselves, so an approval there proves nothing.

## What the file looks like

One heading per field, then its text or list. Punctuation that Markdown would interpret is
escaped, so text from a document stays text: it cannot become a link, an image or a heading.
Characters that a screen hides are written visibly, for example `[U+202E]`. When an AI took part,
the file ends with *Prepared with AI assistance and approved by a person.*

The name is `<name>-<first 16 digits of the SHA-256>.md`. It never contains text from the document
or from the model.

## Who can approve

- Not the person who started the run.
- Not a person who edited the text, in any of its versions. This also holds after a later edit by
  somebody else: if Ann edits and then Bob edits, neither can approve. A third person approves, or
  somebody rejects and the agent writes the text again. With only two reviewers, agree on who edits.
- An edit never saves anything. It opens the gate again.

## When it does not work

Magister never overwrites and never repeats a write by itself after a restart.

| The page says | What it means | What to do |
|---|---|---|
| *The approved file was not saved. Nothing was written.* | The folder is missing, full or not writable, or another file has that name | Fix the cause. A manager releases the Andon: the same file is saved, with no new approval. This also works after a restart |
| *The folder is no longer the one the server opened* | It was deleted and created again | Restart the server, then release the Andon |
| *It is not certain that the approved file was saved* | The outcome could not be confirmed | Look for the file name shown and compare its SHA-256. If the content is wrong, move the file away. Then release the Andon |
| *The run ended before the save was confirmed* | The server stopped during the save, or could not record its outcome | Look for the file. If it is not there, start a new run |

After three failed attempts the run ends as failed.

To compare a SHA-256:

```powershell
Get-FileHash D:\Magister\approved\document-brief-0123456789abcdef.md
```

A crash can leave a file named `.magister-*.tmp`. `magister connectors check` lists it. It may
hold approved text, so a person looks at it and removes it.

## The folder

- An absolute path on a local disk. Network folders (`\\server\share`, mapped drives) are refused.
  **On Linux and macOS a mounted network share is not recognised**: do not use one.
- Not through a link or a junction, not the root of a disk.
- Not the workspace, nor a folder that contains or is inside the workspace, the database, the
  configuration, a secrets folder or another connector's folder.
- On Windows, while the server runs, the folder cannot be renamed or removed.
- A connector serves simulated lines or real ones (`<name>_live`), never both: made-up results do
  not land among real ones. A demo server (`--demo`) refuses connectors.

## What this does not promise

- **A file in the folder is not proof of an approval.** Anyone who can write there can add one.
  The proof is the SHA-256 in a verified audit chain ([Audit trail](audit.md)).
- Whoever controls the folder's parent, or the account the server runs with, can redirect or
  change files.
- A Python handler can still write files by itself. This page covers `builtin.save` only.
- Not tried: folders synchronised by OneDrive or similar, and antivirus software that locks new
  files.
