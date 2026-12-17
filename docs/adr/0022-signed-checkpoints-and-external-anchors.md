# ADR 0022 — Signed audit checkpoints and external anchors

- Status: **Accepted** (Architect, 2026-12-17), with decisions A to G below
- Date: 2026-12-17
- Depends on: ADR 0002 (engine, gates, audit), ADR 0019 (beta-to-production compatibility
  rules: beta pieces and production services behind the same interface, with contract tests),
  ADR 0021 (pluggable identity and secrets, in review: `SecretsProvider`)
- Reviews: two second-model reviews before acceptance (Fable on the first version, Sonnet on
  head 6cf5f06); see the review sections at the end

## Context

The audit trail is a SHA-256 hash chain per run, sealed by a closing record, kept in SQLite
behind append-only triggers, with an optional HMAC per record (`audit_key`). It proves
integrity only to whoever holds the HMAC key, and that same person can forge. Two attacks stay
open (threat model, item 3):

1. **Whole-chain rewrite.** Anyone who can write the database file and holds the key (an
   operator, an administrator, the server itself) can rebuild a chain that verifies.
2. **Truncation.** Removing the end of a chain leaves a chain that still links up; only
   `--require-sealed` (for ended runs) or an `--expect-head` kept by hand notices.

Production also needs evidence a third party (an auditor, a market surveillance authority, a
customer) can check **without** a secret that would also let them forge. That is an asymmetric
signature: Ed25519, small and fast, with a mature implementation in `cryptography`.

## Decision

### 1. What is signed: periodic signed checkpoints over the head, not every record

A **checkpoint** is a small object, separate from the chain:

```json
{"format": "magister.checkpoint/1", "run_id": "...", "seq": 41, "head": "<sha256 of record 41>",
 "sealed": false, "ts": "<writer clock>", "key_id": "<16 hex>", "alg": "ed25519", "sig": "<hex>"}
```

`sig` is Ed25519 over the canonical JSON of every other field (`key_id` and `alg` included).
`key_id` is the first 16 hex characters of the SHA-256 of the raw public key. A checkpoint is
written when a run is sealed (always) and every N records (`every=N`, optional), and can be
written on demand (`magister audit anchor`, `AnchoredAuditStore.checkpoint_now`).

Why not a signature in every record:

- **The chain already does the per-record work.** Each record holds the hash of the previous
  one, so one signature over the head covers every record before it. Per-record signatures add
  no integrity the head signature does not already give.
- **The signature alone does not close the open attacks; the anchor does.** Whoever holds the
  signing key can re-sign a rewritten chain, and a signed chain can still be cut short. What
  stops both is publishing the head where the writer cannot take it back. Publishing every
  record to write-once storage would put a network write on the engine's critical path for
  every record and one storage object per record; a checkpoint per seal and per N records keeps
  that bounded.
- **The record format does not change** (section 4), so nothing written today and no reader in
  the field is affected.
- **Signing moves off the append path.** A later step can sign checkpoints in a separate
  process or a KMS without the engine holding a private key at all.

The cost is a **window**: records after the last checkpoint are not anchored, and cutting them
off is not detectable. With `every=N` and a working anchor the window is under N records while a
run is live; with the default `every=0` it is the whole run until the seal; failed publishes
widen it. Once a run is sealed the window must be closed: verification with anchors fails for a
sealed run whose seal is not anchored, with or without `--require-sealed`. A live run with no
checkpoint yet fails verification with anchors ("no anchored checkpoint").


### 2. Anchors: the `AnchorSink` protocol

```python
class AnchorSink(Protocol):
    def publish(self, checkpoint: Checkpoint) -> None: ...
    def checkpoints(self, run_id: str | None = None) -> list[Checkpoint]: ...
```

Contract (run by `tests/test_anchoring.py` against every implementation): a publish never
overwrites, changes or removes anything published before; republishing is harmless; every
checkpoint ever published for a run is returned, conflicting ones included (a conflict is
evidence, never resolved by the sink), in seq order; anything stored that is not a valid
checkpoint makes reading fail (fail closed); a publish that returned is durable.

Implementations:

| Sink | Role | Immutability comes from |
|---|---|---|
| `FileAnchorSink` | beta | one JSON Lines file opened in append mode only; as immutable as the place it lives (another host or user, `chattr +a`, a write-once volume) |
| `DirectoryAnchorSink` | conformance | one file per checkpoint, created exclusively and made read-only, under `run-<id>/<seq>-<head>-<content hash>.json`: the key layout an object store uses |
| S3 Object Lock, Azure immutable blob | production (not in this change) | the storage's retention policy in compliance mode / a locked time-based retention policy; same key layout, `If-None-Match: *` (S3) or `If-None-Match: *` on Put Blob (Azure) so an existing key is never replaced |

`AnchoredAuditStore` wraps any `AuditStore`: after each record is stored it publishes a
checkpoint when one is due. The engine needs no change (it takes a store). A failed publish
never fails the append (the record is already stored, and failing there would leave the
engine's chain state behind the store); it is logged, counted (`magister.audit.checkpoints`,
`outcome=failed`) and retried on later appends (decision C). The seal has no next record, so it is
tried `seal_attempts` times (default 3); the retry state is in memory, and a sealed run whose
seal could not be anchored fails `audit verify --anchors` until it is re-anchored
(`magister audit anchor`, which first checks the chain, with `--key-file` its HMAC, and that the
run's earlier checkpoints agree with it). An interrupt (`BaseException`) from the sink is
re-raised after the record is stored, with the run left pending. A sink must bound its own time:
a sink that hangs holds up the run. The directory sink writes a temporary file and links it under
its final name, so a crash never leaves a partial checkpoint; a torn line in the file sink makes
reading fail until an operator moves the file aside (kept as evidence) and starts a new one. Wiring into the
Control Room config and the demos is left for a follow-up, so this change stays out of files
other open work touches.

### 3. Keys: a small local interface, wired to `SecretsProvider` later

Signing goes through a `CheckpointSigner` protocol (`key_id`, `algorithm`, `sign(payload)`),
implemented by `Ed25519Signer`. The private key comes from a `SecretsProvider`: a local,
structural protocol with only `get(name) -> object with reveal() -> str, or None`. It is named
the same as ADR 0021's `SecretsProvider` and has the same shape on purpose, so there is one
secrets abstraction: that provider plugs in without this module importing it
(`Ed25519Signer.from_secrets_provider(provider)`, secret `AUDIT_SIGNING_KEY`), and once ADR 0021 lands the
local protocol is replaced by an import. The secret holds a PKCS#8 PEM or
the 32-byte seed in hex. A KMS or HSM signer implements `CheckpointSigner` itself and never
exposes the key. `Ed25519Signer` never prints or pickles its key.

Verifiers hold only public keys (`CheckpointKey`, PEM or hex). They must get them through a
channel the writer does not control (the release notes, a signed configuration repository, the
auditor's own copy): a public key read from the same server proves nothing.

**Rotation.** A new key gets a new `key_id`. Switch the signer; old checkpoints stay valid
under the old public key, which verifiers keep (`--public-key` can be repeated). Verification
with keys fails on any checkpoint of the run whose key was not given, so a retired key must be
kept for verification as long as its checkpoints matter, and the private part destroyed.
**Compromise.** A stolen key lets the thief add validly signed checkpoints, but not remove the
genuine ones from the anchor; a forged chain then disagrees with the genuine checkpoints and
fails. What a stolen key does allow is signing a *continuation* of a run that was never
checkpointed past some point. Revocation with a cut-off time (`key_id` not trusted after T, using
the storage's own timestamps, not the checkpoint's `ts`) is future work.

### 4. Formats and versions: records unchanged, checkpoints versioned, an N-1 reader

The audit **record** format does not change. That was a choice: `AuditRecord.from_json` builds
the record with `cls(**json)`, so a reader one version older (N-1) would reject any record that
gained a field, and a field included in the hash cannot be ignored by a reader without breaking
the hash. Keeping signatures out of the records is what keeps every N-1 reader working:

- **N-1 reader, new data.** A release without this change reads databases written with it:
  the audit table is identical; checkpoints live elsewhere.
- **New reader, old data.** Chains written before this change verify as before
  (`verify_records` is unchanged). With `--anchors` they fail with "no anchored checkpoint"
  until someone anchors them (`magister audit anchor`), which proves the head from that moment
  on, not before.
- **Checkpoints** carry `format: magister.checkpoint/1`. A reader refuses any other format and
  any missing, extra or mistyped field with an error, never a guess. A future
  `magister.checkpoint/2` reader must keep reading `/1` for at least one minor release.
- **Rule for any future record format change:** add an explicit `v` field to new records; the
  reader of release N reads `v` N and N-1, and refuses unknown versions explicitly. This ADR
  does not bump it because nothing in the record needs to change.

### 5. Verification

`magister audit verify --anchors PATH [--anchors PATH] [--public-key FILE ...]` runs the
existing checks (chain, HMAC with `--key-file`, `--expect-head`, `--require-sealed`), then for
each run: it fails when the records stored under the run id belong to another run, when the run has no checkpoint, when the run is sealed but the seal is not anchored, when any checkpoint's head differs from the
record at its seq ("rewritten"), when a checkpoint points past the end of the chain
("truncated"), when a checkpoint misstates the seal and, with `--public-key`, when any
checkpoint of the run is unsigned, signed by a key not given, or not validly signed. Without
`--run` it also fails for every anchored run that is missing from the database. Unreadable
anchors fail the whole verification. Signed checkpoints checked without `--public-key` fail with
exit status 3 unless `--no-signature-check` is given (decision B). Python:
`verify_with_anchors(records, checkpoints, ...)`, which raises `UncheckedSignatures` in that case
unless `allow_unchecked_signatures=True`.

### 6. Optional extra

`cryptography` is only in `magister[signing]`. Without it nothing changes; unsigned anchoring
still works; signing, `--public-key` and `audit keygen` fail with a message naming the extra.
CI checks both: the core without the package, then `tests/test_anchoring.py` and mypy with it.

## Threat model delta

| Attack | Before | After (signed checkpoints in a retention-locked store) |
|---|---|---|
| Edit one record | detected (hash) | detected |
| Whole-chain rewrite by someone with DB write access **and** the HMAC key | not detected | detected up to the last checkpoint |
| Truncation of the tail | detected only by `--require-sealed` or a hand-kept head | detected up to the last checkpoint; after it, not detected (the window) |
| Deleting a whole run | not detected | detected when verifying the whole database against the anchors, if the run had at least one checkpoint (also when another run's rows are copied under its id) |
| Third-party verification | needs the HMAC key, which also forges | public key only |
| Stolen signing key | n/a | can add checkpoints, not remove them; forged chains still disagree with genuine checkpoints; continuations of uncheckpointed runs are possible until revocation exists |
| Anchor store writable by the writer (beta file sink on the same host) | n/a | no gain against that writer; beta only |
| Anchor unavailable | n/a | writes continue (logged, counted, retried; the seal a few times); a sealed run whose seal was never anchored fails verification; records after the last checkpoint of a run that never reached its seal stay in the window |
| Junk appended to the anchor | n/a | verification fails (fail closed: a denial of service, never a false OK) |
| Checkpoints read without `--public-key` | n/a | signatures are not checked at all: the result trusts the anchor store alone (says "signatures not checked") |
| Checkpoint `ts` | n/a | writer's clock, not evidence; use the storage's timestamps |

Unchanged: handlers are trusted code; the HMAC is still useful against people without the key;
none of this proves a record was *true*, only that it was not changed after the checkpoint.

## Consequences

- One new module (`magister.anchoring`), additive CLI options, a CLI `audit anchor` and
  `audit keygen`, an optional extra. `audit.py` and `engine.py` are untouched.
- Production needs an object-store `AnchorSink` (S3 Object Lock or Azure immutable blob) that
  passes the same contract tests, and the Control Room configuration to enable anchoring. Both
  are follow-ups.
- Not a legal statement: whether checkpoints help with record-keeping duties (AI Act Art. 12,
  Art. 19) needs a human legal review before anyone claims it.

## Alternatives rejected

- **Ed25519 signature in every record.** Changes the record format (breaks N-1 readers) and does
  not stop truncation or re-signing by the key holder; the anchor is what does.
- **Checkpoints as records inside the chain.** The chain is sealed by its closing record, so the
  final checkpoint could not follow it; and an anchor kept in the same database the attacker
  controls anchors nothing.
- **A transparency log (Merkle tree across runs, RFC 9162 style).** Stronger (consistency proofs,
  one anchor for all runs), and a natural next step; too much machinery for the first step.
- **Failing the append when anchoring fails.** Would stop the line on a storage outage and leave
  the engine's chain state behind the store; detected at verification instead.

## Second-model review (2026-12-17)

An independent model tried to break the change before the PR. Fixed, with regression tests in
`tests/test_anchoring.py`: a deleted run hidden by copying another run's rows under its id
(blocker: now refused by `audit verify --anchors`; plain `audit verify` is unchanged, since
without anchors a deleted run cannot be detected anyway); a sealed run whose seal was not
anchored passing without `--require-sealed` (now always fails; the seal is retried); `audit
anchor` vouching for a chain with the wrong HMAC or one its earlier checkpoints disown; the
"unsigned" label on checkpoints whose signatures were simply not checked; non-atomic directory
publishes; an interrupt from the sink leaving the run unmarked; `keygen` leaving a lone private
key behind; non-Ed25519 keys raising a traceback. Not changed, and stated above instead: the
window after the last checkpoint, deleted runs that never had a checkpoint, the file sink's
per-process lock, and that a hanging sink holds up the run.

## Architect's decisions (2026-12-17)

Taken on the second review (Sonnet, head 6cf5f06: "accept with changes", two findings confirmed
by probes). They amend the sections above where they differ.

- **A. A first anchor is explicit.** `magister audit anchor` on a run with no earlier checkpoint
  refuses unless `--first-anchor` is given, and then prints that it vouches for the chain as it
  is now. The probe showed it otherwise laundered a chain rewritten with a valid HMAC.
- **B. Signed checkpoints are not accepted unchecked by default.** `verify --anchors` fails with
  exit status 3 when any checkpoint of a run is signed and no `--public-key` is given, unless
  `--no-signature-check`; tampering (status 2) outranks it. The probe showed a checkpoint signed
  by an unrelated key passing.
- **C. A failed seal anchor is visible, never the Andon.** After `seal_attempts` tries the run
  is listed in `AnchoredAuditStore.unanchored_seals`, an alert chain
  `anchoring-alert-<run>-<seq>` (`run.started` with run, seq and head, `audit.anchor_failed`,
  `run.ended`, HMAC-signed with the engine's key when given) is written to the audit store and
  anchored like any run, and the metric counts `outcome=seal_unanchored`. The run itself cannot
  take the event: it is already sealed. Pending runs are retried on later appends to the store
  (one per append, none while the anchor is failing). Retry state is in memory and lost on a
  restart; the alert chain says which run to re-anchor with `magister audit anchor`. Persisting
  it was not cheap without touching the engine and is not done.
- **D. Nothing is anchored by default in this beta.** Wiring into `magister serve` and the demos
  is a follow-up. `FileAnchorSink` is beta only and not evidence.
- **E. Key loading.** The private key is the secret `AUDIT_SIGNING_KEY` (accepted by ADR 0021's
  `check_name`). The CLI reads it from `--secrets-dir` with the file checks of ADR 0021's
  `FileSecretsProvider` (POSIX: refused if others can access it, its group can write it, or
  another user owns it); `keygen` writes it there with mode 600. Until PR #35 lands the reader
  and the `SecretsProvider` protocol are local copies of that contract; when it lands they are
  replaced by imports from `magister.secrets`.
- **F. The window is stated, not hidden.** Records after the last checkpoint are unprotected; with
  the default `every=0` that is the whole live run until its seal. Unsealed chains (live runs,
  engine control chains) fail `verify --anchors` until they have a checkpoint.
- **G. Status.** Accepted.
