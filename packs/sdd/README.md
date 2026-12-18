# Magister SDD pack

Governed spec-driven development: a feature request becomes requirements, a design, tasks and
code, each approved by a person, and is published only when every acceptance criterion has a
passing check. Design and limits: [ADR 0015](../../docs/adr/0015-governed-sdd-pack.md)
(Accepted); comparison with AWS Kiro and GitHub Spec Kit: [docs/sdd.md](../../docs/sdd.md).

```
request ─ steering ─ requirements ─ [gate_requirements] ─ design ─ [gate_design] ─ tasks ─ [gate_tasks]
  ─ implement ─ [gate_code] ─ checks ─ traceability ─ [gate_release] ─ publish
```

Builds on the SDLC pack (`magister-sdlc`): same path rules, patch format and out-of-process
check runner, imported, not copied.

## Try it (offline, no keys, Linux or macOS)

```bash
pip install -e . -e packs/sdlc -e packs/sdd
magister demo sdd --persona careful      # spec rework at gate_code, then published (exit 0)
magister demo sdd --persona rubberstamp  # approves everything; publish refuses (exit 1)
magister demo sdd --live                 # refused: checks not yet behind a proven boundary (exit 2)
```

The story: request `SHOP-7` asks for free shipping from 50.00 EUR on a toy repository with
Kiro-style steering files (`.kiro/steering/product.md`, `tech.md`, `structure.md`) and an
architect's check file whose cases name the criteria they verify.

- **careful** approves the requirements, design and tasks. At `gate_code` the validator sees
  that exactly 50.00 EUR still pays shipping (`>` instead of `>=`) and that an empty cart would
  pay 4.90 EUR with no rule for it in the spec, and rejects with a note: the run goes back to
  `requirements`. The agent adds `REQ-2` (an EARS "unwanted behaviour" criterion), the design,
  tasks and code are redone with the note and approved again, the matrix shows 3/3 criteria
  verified and 3/3 agent claims confirmed, and the release is written to
  `outbox/SHOP-7/`: `.kiro/specs/free-shipping-from-50-eur/{requirements,design,tasks,traceability}.md`
  and `SHOP-7.pr.json`.
- **rubberstamp** approves everything at once. The first code charges exactly 50.00 EUR and
  an empty cart, while the agent claims both tasks done with passing checks. The matrix shows
  the claims disagreeing with the evidence (below). The case for the empty cart verifies
  `REQ-2.AC-1`, which the approved requirements do not have. `publish` recomputes the matrix
  and refuses, though every gate said yes.

The repository in the demo folder is never modified.

## The traceability matrix

Shown at `gate_release` and published as `traceability.md`:

```
Acceptance criteria: 3, with a check: 3 (100.0%), verified: 3 (100.0%)
criterion    ears       tasks      files            checks   status
REQ-1.AC-1   event      T-2        shipping.py      1/1      verified
REQ-1.AC-2   event      T-1,T-2    shipping.py      2/2      verified
REQ-2.AC-1   unwanted   T-3        shipping.py      1/1      verified
Agent self-report vs evidence: 3/3 claims confirmed (accuracy 100.0%); no claim: none
Release ready: every criterion has a passing check.
```

## The agent says done, the checks say no

The `implement` agent also claims, per task, `claimed_status` (done, partial, not_done),
`claimed_checks_passing` and a note. The claim is data, never trusted. `traceability`
compares it with the check results of the criteria the task serves, and the comparison is
shown at `gate_release`, published in `traceability.md` and stored as the `self_report`
artifact (its hash is in the audit chain). The rubberstamp run shows:

```
REQ-1.AC-2   event      T-1,T-2    shipping.py      1/2      failing
Agent self-report vs evidence: 0/2 claims confirmed (accuracy 0.0%); no claim: none
SELF-REPORT DISAGREES: T-1 claimed done, linked check failed (REQ-1.AC-2)
SELF-REPORT DISAGREES: T-1 claimed checks passing, some failed (REQ-1.AC-2)
```

A missing or malformed claim never fails the run: the task is marked `no claim`. The run's
self-report accuracy (claims confirmed / claims made) is also in the PR payload. Claims never
change a status or the release rule; the evidence decides.

`publish` refuses while any of these holds: a criterion with no check case; a failing case for a
criterion; a check file that did not pass; a check case verifying an id the approved
requirements do not have; a task that serves no requirement; a requirement with no task.

## Using it on your repository

```python
from pathlib import Path
from magister import Engine, load_line
from magister_sdd.handlers import Workspace, make_handlers

ws = Workspace(repo=Path("my-repo"), outbox=Path("releases"), checks=("check_feature.py",))
engine = Engine(make_handlers(ws), llm=..., audit_store=...)
run = engine.start(
    load_line(".../sdd_feature.line.yaml"),
    triggered_by=...,
    initial={
        "request": {
            "key": "APP-12",
            "title": "...",
            "description": "...",
            "allowed_paths": ["app/rules.py"],
            "checks": ["check_feature.py"],
        },
    },
)
```

A check file is data, never executed by the pack:

```python
CHECK = {
    "module": "shipping",
    "function": "shipping_fee",
    "argument": "decimal",
    "cases": [
        {"input": "50.00", "expected": "0.00", "verifies": ["REQ-1.AC-2"]},
    ],
}
```

## Guarantees in this line
- **Every AI step has its own gate**, and removing one before an external step makes the line
  fail to load. A rejection returns the work to an earlier station with the reviewer's note
  (`gate_design`, `gate_code` -> `requirements`; `gate_tasks` -> `design`), at most twice per
  gate.
- **No invented ids, no scope creep.** Requirement and criterion ids are sequential; criteria
  must be EARS; design, tasks and patch may reference only known ids and only files the step
  before allows. Re-validated by every step that acts on them, also after a person edits one.
- **The release is the one approved, and only at full coverage.** See above; independent of
  what the gates said.
- **Steering is recorded**: each steering file's hash is in the audit chain.

## What is not guaranteed
The checks run the approved code with the SDLC runner, which is **not a sandbox** (ADR 0011):
it runs as your user. The pack therefore refuses live models for the code. A check proves only
its listed cases, and the EARS check is structural. See ADR 0015, "What this does not
guarantee".
