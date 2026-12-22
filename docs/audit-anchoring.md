# Signed checkpoints and external anchors

[Italiano](audit-anchoring.it.md) · Decision record: [ADR 0022](adr/0022-signed-checkpoints-and-external-anchors.md) (Accepted)

The [audit trail](audit.md) is a hash chain: changing a record breaks it. On its own it cannot
show that someone who can write the database **and** holds the HMAC key rebuilt a whole chain,
or cut off its end. Checkpoints close that gap, up to the last checkpoint:

- a **checkpoint** says "run R had head H at record N", optionally signed with **Ed25519**;
- it is published to an **anchor**: storage the audit writer can add to but cannot rewrite;
- `magister audit verify --anchors` fails when the chain and its checkpoints disagree, and
  `--public-key` lets anyone check the signatures **without a secret**.

The record format does not change. Chains written before this feature verify as before, and an
older Magister reads databases written with it.

## Install

```bash
pip install -e ".[signing]"   # from the repository root; Ed25519 via the cryptography package
```

Without the extra everything works as before, and unsigned checkpoints can still be anchored;
signing, `--public-key` and `audit keygen` stop with a message naming the extra.

> **Beta: nothing is anchored by default.** No host builds an anchored store in this beta: the
> Control Room (`magister serve`) and the demos do not anchor (wiring them is a follow-up). You
> turn it on yourself, as below.

## Quick start

```bash
mkdir -p secrets && chmod 700 secrets
magister audit keygen --secrets-dir secrets --public audit-signing.pub
# the private key is secrets/AUDIT_SIGNING_KEY (mode 600 on POSIX; on Windows restrict its ACL);
# give audit-signing.pub to whoever verifies, through a channel the server does not control

mkdir anchors
magister audit anchor --db audit.db --anchors anchors --secrets-dir secrets --first-anchor
# on Windows, where file permissions cannot be checked, add --allow-unchecked-permissions
# once the folder is protected with ACLs (ADR 0021)
magister audit verify --db audit.db --anchors anchors --public-key audit-signing.pub --require-sealed
```

`audit anchor` publishes the current head of every run (or `--run <id>`). It refuses a chain
that does not verify (with `--key-file`, also its HMAC) or that disagrees with the run's
earlier checkpoints, and skips a run whose head is already anchored. A run with **no earlier
checkpoint** is anchored only with `--first-anchor`, and the output says so: a first anchor
vouches for the chain **as it is now**, whatever happened to it before, including a rewrite by
someone holding the HMAC key. An existing directory is a directory anchor; any other path is a
JSON Lines file.

The private key is read as the secret `AUDIT_SIGNING_KEY` from `--secrets-dir` (the contract of
ADR 0021's file secrets provider): on POSIX a file others can access, its group can write, or
another user owns is refused.

## Anchoring every run automatically

Wrap the audit store; the engine needs no change:

```python
from magister import Engine, SqliteAuditStore
from magister.anchoring import AnchoredAuditStore, DirectoryAnchorSink, Ed25519Signer

signer = Ed25519Signer.from_secrets_provider(provider)  # reads the secret AUDIT_SIGNING_KEY
store = AnchoredAuditStore(
    SqliteAuditStore("audit.db"),
    DirectoryAnchorSink("/mnt/worm/anchors"),
    signer=signer,
    every=50,
    audit_key=audit_key,  # the engine's HMAC key, for the alert chains below
)
engine = Engine(handlers, llm=llm, audit_store=store, audit_key=audit_key)
```

A checkpoint is published when a run ends and every `every` records. **Records after the last
checkpoint are not protected**: cutting them off is not detected. With the default `every=0`
that window is the **whole live run**, until its seal; set `every` to shrink it. A live run with
no checkpoint yet, and an engine control chain (never sealed), fail `verify --anchors` with "no
anchored checkpoint", so verify live databases against anchors only with `every` set.

If the anchor is unavailable the run goes on, never the Andon: the failure is logged, counted in
the metric `magister.audit.checkpoints` (`outcome=failed`) and retried (by the run's next record,
and one pending run per later append to the store). A seal is tried three times
(`seal_attempts`). If its checkpoint still cannot be published:

- the run is listed in `store.unanchored_seals` until a retry succeeds;
- an **alert chain** `anchoring-alert-<run>-<seq>` is written to the audit store (`run.started`
  naming the run, seq and head; `audit.anchor_failed`; `run.ended` with status
  `anchor_failed`), HMAC-signed with `audit_key` and sealed, so it shows wherever runs are listed;
- the metric counts `outcome=seal_unanchored`.

Retry state is kept in memory: after a restart a failed seal is not retried by itself. Its alert
chain names it; run `magister audit anchor --run <id>` (with `--first-anchor` if the run had no
checkpoint before the seal). Until then `verify --anchors` fails that run.

## What `verify --anchors` checks

On top of the usual checks (chain, `--key-file`, `--expect-head`, `--require-sealed`), for each
run it fails when:

| Message | Meaning |
|---|---|
| `the records stored as run X belong to another run` | another run's rows were copied under this id |
| `no anchored checkpoint for this run` | nothing was anchored for it |
| `record N differs from its anchored head (chain rewritten)` | the chain was rebuilt |
| `seq N was anchored but the chain ends at seq M (truncated)` | records were cut off |
| `anchored but missing from the database` | a whole run was deleted (only without `--run`) |
| `checkpoint at seq N is not signed` / `... signed by key K, not a given key` / `... has no valid signature` | with `--public-key`: unsigned, unknown key or forged signature |
| `the run is sealed but its end is not anchored` | the seal was never anchored: run `audit anchor` |
| `checkpoints are signed but no public key was given` | exit status **3**: pass `--public-key`, or `--no-signature-check` |
| `FAIL  anchors  ...` | the anchor holds something that is not a checkpoint: nothing is trusted |

Exit status: 0 all verified, 2 something failed (tampering wins over everything else), 3 the only
problem is signed checkpoints checked without a key, 1 a usage error or a file that cannot be read as
an audit database ([what to do](audit.md#a-database-that-cannot-be-read)). `verify` and `anchor` open the
database read-only: checkpoints go only to the anchors.

An `OK` line ends with, for example, `anchored to seq 41 (3 checkpoints, signed by 1f2e...)`
and, when some records come after the last checkpoint, how many: cutting those off would not be
detected. `--anchors` and `--public-key` can be repeated (several anchors, rotated keys).

> **`--no-signature-check` checks no signature at all.** The result then rests on the anchor
> store alone: it is only as good as the guarantee that nobody who can rewrite the chain can also
> write that store. Anyone who can add to the anchor (even an append-only file) can add
> checkpoints for a forged chain, though not remove the genuine ones. For evidence, always pass
> `--public-key` with a key you obtained through a channel the server does not control.

## Keys

- Private key: PKCS#8 PEM, or the 32-byte seed as 64 hex characters. Keep it in a secrets
  manager; the signer never prints or pickles it. `keygen` writes it as `AUDIT_SIGNING_KEY` in
  `--secrets-dir`, mode 600 on POSIX; on Windows restrict the file's ACL yourself.
- Public key: PEM, or 64 hex characters. Its **key id** is the first 16 hex characters of the
  SHA-256 of the raw key, printed by `keygen` and written in every checkpoint.
- **Rotation**: create a new pair, switch the signer, keep the old public key for verification
  (`--public-key old.pub --public-key new.pub`), destroy the old private key.
- **Compromise**: a stolen key can add checkpoints, not remove the ones already anchored, so a
  rewritten chain still fails. Revoking a key from a point in time is not implemented yet.

## Anchors

| Anchor | Use | What makes it immutable |
|---|---|---|
| `FileAnchorSink` (a `.jsonl` file) | **beta only, not evidence** | only where it lives: another host or user, `chattr +a`, a write-once volume. On the same disk as the database, with the same permissions, it adds nothing against that writer. A torn last line (a crash mid-write) makes reading fail: move the file aside, keep it as evidence, start a new one, and pass both to `--anchors` once the torn line has been examined |
| `DirectoryAnchorSink` (a directory) | conformance, tests, a WORM mount | each checkpoint is a new read-only file, written to a temporary name and linked under its final name, never overwritten: `run-<id>/<seq>-<head>-<content hash>.json`. Create the directory first: a path that is not an existing directory is taken as a file anchor |
| S3 Object Lock / Azure immutable blob | production | the storage's retention policy (adapter not included yet) |

### Plugging in object storage

An adapter implements `publish` and `checkpoints` and must pass the contract tests in
`tests/test_anchoring.py` (add it to `SINKS`). Keep the directory sink's key layout.

- **S3 Object Lock**: a bucket created with Object Lock, a default retention in **compliance**
  mode (governance mode can be lifted by privileged users) longer than you must keep the audit.
  `publish` is a `PutObject` with `If-None-Match: *` so an existing key is never replaced, plus
  a content checksum; `checkpoints` lists the `run-<id>/` prefix and reads each object. The
  writer's credentials allow `PutObject` and `GetObject` only, never `PutObjectRetention`,
  `PutBucketObjectLockConfiguration` or delete.
- **Azure immutable blob storage**: a container with a time-based retention policy, **locked**
  (an unlocked policy can be removed), or version-level immutability. `publish` is a Put Blob
  with `If-None-Match: *`; `checkpoints` lists by prefix. The writer's identity has no right to
  change or delete the policy.

In both cases the storage's own timestamps, not the checkpoint's `ts` field (the writer's
clock), are the evidence of when a head existed.

## What it does not prove

- Records after the last checkpoint: cutting them off is not detected. With the default
  `every=0` that is the whole live run. Use `every`.
- That a record is true: only that it did not change after its checkpoint.
- Anything, if the anchor is writable by the same person who writes the database.
- Nothing here is a legal statement; using it for AI Act record-keeping needs a legal review.

Next: [Audit trail](audit.md) · [Threat model](security/threat-model.md)
