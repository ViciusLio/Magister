# Runbook: MagisterAuditVerificationFailed (page)

**What it means.** `magister audit verify` reported `FAIL` for at least one run's hash chain.
Either a record was changed, removed or forged, or the file is damaged. The audit trail is the
legal record ([docs/audit.md](../../../docs/audit.md)); until you know which, treat it as a security
incident. Nothing here is a reason to "re-run until it passes".

**First checks (10 minutes, read-only).**
1. Do not touch the database. Make a copy of the file and its `-journal`/`-wal`/`-shm` files first, if there are any; investigate the copy.
2. Which runs? `magister audit verify --db <copy>` prints `FAIL <run id> <reason>` per run. Note the run ids and reasons; they contain no record content.
3. One run or many? One run with a read error after a disk event points to damage. Several runs, or a reason about a hash or signature, points to alteration or a wrong key.
4. Wrong key? If the probe was just reconfigured, run the check with the key that was used when the runs were written (`--key-file`). A rotated or missing key explains a signature failure and nothing else.
5. Is the probe itself broken? `magister_audit_verification_probe_error` = 1 means the verifier could not run (missing file, timeout, a database that is locked, in WAL mode or left by a crash), not that a chain failed. Run `magister audit verify` by hand: its `error:` line says what to do. Then recheck.
6. Compare with the last backup: does the same run verify there?

**Who decides.** The **architect** decides whether this is an incident; the **manager** is told at once. If alteration is possible, treat it as a personal-data and AI Act record-keeping matter and involve the person responsible for legal and security review. Do not delete, repair or "re-seal" a chain to clear the alert: a repaired record is a falsified one. Pulling the global Andon while you investigate is the manager's call.

**Closing.** The alert clears only when verification passes. Write down the cause and the evidence in the incident record, and add an ADR if a control changed.
