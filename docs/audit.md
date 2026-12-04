# Audit trail

Every run writes an append-only record of what happened: who started it, each station, each model
call (with tokens and cost; for real models also `cost_basis`/`cost_known` when the price was
not known, `usage_reported`/`estimate_exceeded` when the usage was missing or above the worst
case, `purpose: json_repair` on a repair call, and `llm.call_failed` with `charged_usd` for a
failed call the provider may have billed, see [Real models](models.md)), each gate request and decision, every Andon event and refusal, and
how the run ended.

## How it is built

- Records are chained: each one carries the SHA-256 of the previous one, per run. Changing or
  removing a record breaks every record after it.
- A run is **sealed** by a closing record. A run that is not sealed is either live or was cut off.
- The SQLite store refuses `UPDATE`, `DELETE` and out-of-sequence inserts with database triggers.
- Optional **HMAC** per record (`audit_key`): without the key nobody can forge a consistent chain.
- Artifacts are stored as canonical JSON and referenced by content hash, so a record proves
  which exact content a person decided on.
- Refused actions are recorded too (a denied approval, a denied Andon), coalesced per time window
  with a repeat count so they cannot be used to flood the log.
- Global Andon events go to an engine-wide "control" chain.

## Verify it

```bash
magister audit verify --db audit.db                       # every run
magister audit verify --db audit.db --run <id>            # one run
magister audit verify --db audit.db --key-file key.txt    # also check HMAC signatures
magister audit verify --db audit.db --run <id> --expect-head <hash> --require-sealed
```

From Python: `magister.verify_records(records, key, expect_head, require_sealed)`.
The Control Room runs the same check server-side and shows the result on each run.

## What it cannot prove alone

Someone with full write access to the database and no key can rebuild a consistent chain, and
truncating the end of a chain is invisible unless you stored the head somewhere else. For
evidence that must stand up later, use an HMAC key and keep run heads in a separate system
(for example write-once storage). External anchoring is on the [roadmap](ROADMAP.md).

Next: [Observability](observability.md) · [Threat model](security/threat-model.md)
