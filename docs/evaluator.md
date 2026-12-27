# The automatic check before the human (evaluator, phase 1)

[Italiano](evaluator.it.md)

A gate is where a person decides. The **evaluator** makes that decision easier: before a gate
opens, a station's output can be checked by **code**, and sent back to the station with the
check's notes if it fails. The person then looks at work that has already passed the obvious
tests. Design and decisions: [ADR 0027](adr/0027-automatic-evaluator-before-the-gate.md).

**What it is not.** In phase 1 the check is deterministic code, not a model. The check
filters; it never approves. The last attempt always goes to the gate, and a person still
decides. An AI judge (a model that scores the work) is phase 2 and is not built.

## What happens

1. An `agent` or `inspector` station that a gate reviews declares an `evaluate:` block.
2. When the station finishes, the engine runs the named check on its output.
3. If the check fails, the attempt is marked `returned` and the station runs again with the
   check's notes, up to `max_auto_retries` times (1 to 3).
4. The loop stops on a pass, when the retries are used, when an attempt does not improve, on an
   evaluator error, or when an attempt is too large to send back. The last attempt goes to the
   gate in every case.
5. The gate page shows every attempt, the check's verdict and a diff. The person's decision
   records the hash of what they were shown, and the engine refuses a decision whose hash
   differs.

```yaml
stations:
  - id: legal_review
    kind: agent
    handler: dd.legal_review
    evaluate:
      max_auto_retries: 1          # required, 1 to 3
      max_attempt_bytes: 16000     # required: the largest attempt shown back to the station
      check: dd.citations_check    # a registered, deterministic handler
```

A check inside a parallel group must be marked parallel-safe.

`magister run` prints the same attempts and verdicts in the terminal before it asks.

## See it: due diligence with the citation check

The pack `packs/dd` ships the line `vendor_due_diligence_evaluated`: the same stations as the
due diligence line, with the citation check on each of the three reviewers. A review that cites
a page the dossier does not have, or a quote that is not on its page, goes back to its reviewer
once, inside that reviewer's own branch, before the person at `gate_reviews` sees it.

It runs in the Control Room with the simulated model (the line is hosted when `magister-dd` is
installed; see [Control Room](control-room.md)). There is no command-line demo for it. The check
proves only that the cited pages exist and hold the quotes; whether a claim is right is still
the person's call, and `check_citations` still stops the line after the gate on a bad citation.

## Cost and records

- The worst-case budget counts `1 + max_auto_retries` attempts for an evaluated station, so the
  limit is still known before the run.
- FinOps reports automatic rework as `auto_rework_usd` ([FinOps](finops.md)).
- New audit records: `evaluation.recorded`, `artifact.returned`, `evaluation.ended`. Chains of
  lines without `evaluate:` keep their bytes ([Audit trail](audit.md#automatic-evaluation-before-a-gate-adr-0027)).

## Not built yet

The AI judge (phase 2). See the [roadmap](ROADMAP.md).
