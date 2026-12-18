# Document triage, YAML only

[Italiano](README.it.md)

A line written only in YAML (ADR 0028) that takes an uploaded document (ADR 0026). There is no
Python pack and no Python code in it.

1. **intake**: `builtin.document_reader` re-checks the uploaded file and releases its text as the
   artifact `document`.
2. **triage**: `builtin.prompt_agent` proposes up to five activities, each with an owner role, and
   lists the open questions.
3. **plan_review**: a person answers the questions by rejecting with a note. The agent plans
   again with that note. When the plan is right, the person approves it.
4. **brief** and **checklist** run at the same time (`parallel: workers`), both on the approved
   plan and the document.
5. **final_review**: a person reviews both outputs before the run ends.

Nothing in this line writes or calls out: every output stays in the run, for people to use.

[supplier-onboarding-request.md](supplier-onboarding-request.md) is a synthetic document. Every
company, person, date and amount in it is invented. The simulator follows
[triage.answers.yaml](triage.answers.yaml). The first plan asks two questions. When the reviewer's
note names Finance, the second plan uses it.

## From the command line

Run these from the repository root:

```powershell
magister check examples/document-triage/triage.line.yaml
```

```powershell
magister run examples/document-triage/triage.line.yaml --as alice --file examples/document-triage/supplier-onboarding-request.md --answers examples/document-triage/triage.answers.yaml
```

The run asks for each gate decision at the terminal. A different person must decide, not
`alice`. For an unattended run, pass `--decisions` with a YAML list of
`{gate, by, decision, note}`. `tests/test_document_reader.py` runs it this way in CI.

With `--live --provider NAME`, the document's text is sent to that model provider, as in the
Control Room's live variant. Use only documents you may share with it.

## In the Control Room

The demo stack hosts this line whenever these files are present: `deploy/magister_demo.py`
adds it to `line_files`, and the image copies this folder. Set `MAGISTER_DEMO_PACE_MS` (for
example `800`) to watch brief and checklist work at the same time. To host it yourself, add it
to your server config:

```yaml
line_files:
  - file: examples/document-triage/triage.line.yaml
    answers: examples/document-triage/triage.answers.yaml
    title: Document triage (YAML only)
```

The page then offers an upload for the line. The gates show the document next to the plan.
