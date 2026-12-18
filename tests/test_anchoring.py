"""Signed checkpoints and external anchors (ADR 0022): AnchorSink contract tests run against
every implementation, then tamper tests of `verify_with_anchors` and `magister audit verify`."""

from __future__ import annotations

import os
import pickle
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from magister import Decision, Engine, LineDef, SimClock, SimulatedLLM
from magister.anchoring import (
    AnchoredAuditStore,
    AnchorError,
    AnchorSink,
    Checkpoint,
    CheckpointKey,
    DirectoryAnchorSink,
    Ed25519Signer,
    FileAnchorSink,
    SigningUnavailable,
    UncheckedSignatures,
    make_checkpoint,
    verify_with_anchors,
)
from magister.audit import AuditLog, MemoryAuditStore, SqliteAuditStore, verify_records
from magister.cli import main
from magister.errors import AuditIntegrityError

from .conftest import ALICE, BOB, TOY_LINE, draft, publish

HMAC_KEY = b"test-hmac-key-not-a-secret"
H = "ab" * 32


def cp(run_id: str = "r1", seq: int = 0, head: str = H, *, sealed: bool = False) -> Checkpoint:
    return Checkpoint(run_id=run_id, seq=seq, head=head, sealed=sealed, ts="2026-12-17T00:00:00")


SINKS: dict[str, Callable[[Path], AnchorSink]] = {
    "file": lambda p: FileAnchorSink(p / "anchors.jsonl"),
    "directory": lambda p: DirectoryAnchorSink(p / "anchors"),
}


@pytest.fixture(params=sorted(SINKS))
def make_sink(request: pytest.FixtureRequest, tmp_path: Path) -> Callable[[], AnchorSink]:
    factory = SINKS[request.param]
    return lambda: factory(tmp_path)


def stored_bytes(sink: AnchorSink) -> dict[str, bytes]:
    if isinstance(sink, FileAnchorSink):
        return {"file": sink.path.read_bytes()} if sink.path.exists() else {}
    assert isinstance(sink, DirectoryAnchorSink)
    return {str(p): p.read_bytes() for p in sink.root.rglob("*.json")}


def corrupt(sink: AnchorSink, run_id: str, text: str) -> None:
    if isinstance(sink, FileAnchorSink):
        with open(sink.path, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    else:
        assert isinstance(sink, DirectoryAnchorSink)
        folder = sink.root / f"run-{run_id}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "zzz.json").write_text(text, encoding="utf-8")


# ------------------------------------------------------------------ AnchorSink contract


def test_contract_empty_sink_has_no_checkpoints(make_sink: Callable[[], AnchorSink]) -> None:
    assert make_sink().checkpoints() == []
    assert make_sink().checkpoints("r1") == []


def test_contract_publish_then_read_back_across_instances(
    make_sink: Callable[[], AnchorSink],
) -> None:
    a, b = cp("r1", 1), cp("r1", 0, "cd" * 32, sealed=True)
    make_sink().publish(a)
    make_sink().publish(b)
    assert make_sink().checkpoints("r1") == [b, a]  # ordered by seq, from a fresh instance


def test_contract_filters_by_run_and_lists_all(make_sink: Callable[[], AnchorSink]) -> None:
    sink = make_sink()
    odd = ["r/1", "..", "ä b", "r1"]
    for i, run_id in enumerate(odd):
        sink.publish(cp(run_id, i))
    for i, run_id in enumerate(odd):
        assert sink.checkpoints(run_id) == [cp(run_id, i)]
    assert sorted(c.run_id for c in sink.checkpoints()) == sorted(odd)


def test_contract_publish_never_changes_what_was_published(
    make_sink: Callable[[], AnchorSink],
) -> None:
    sink = make_sink()
    sink.publish(cp("r1", 0))
    before = stored_bytes(sink)
    sink.publish(cp("r1", 1))
    sink.publish(cp("r1", 0, "cd" * 32))
    after = stored_bytes(sink)
    for name, data in before.items():
        assert after[name].startswith(data)


def test_contract_republishing_is_harmless(make_sink: Callable[[], AnchorSink]) -> None:
    sink = make_sink()
    sink.publish(cp("r1", 0))
    sink.publish(cp("r1", 0))
    assert set(sink.checkpoints("r1")) == {cp("r1", 0)}


def test_contract_conflicting_checkpoints_are_both_kept(
    make_sink: Callable[[], AnchorSink],
) -> None:
    sink = make_sink()
    sink.publish(cp("r1", 3, "aa" * 32))
    sink.publish(cp("r1", 3, "bb" * 32))
    assert {c.head for c in sink.checkpoints("r1")} == {"aa" * 32, "bb" * 32}


@pytest.mark.parametrize("junk", ["not json", '{"format": "magister.checkpoint/9"}', "[]"])
def test_contract_unreadable_content_fails_closed(
    make_sink: Callable[[], AnchorSink], junk: str
) -> None:
    sink = make_sink()
    sink.publish(cp("r1", 0))
    corrupt(sink, "r1", junk)
    with pytest.raises(AnchorError):
        sink.checkpoints("r1")
    with pytest.raises(AnchorError):
        sink.checkpoints()


def test_file_sink_keeps_a_torn_line_visible(tmp_path: Path) -> None:
    sink = FileAnchorSink(tmp_path / "a.jsonl")
    sink.publish(cp("r1", 0))
    with open(sink.path, "ab") as fh:
        fh.write(b'{"run_id": "r1", "se')  # a crash mid-write
    sink.publish(cp("r1", 1))  # must not glue itself to the torn line
    with pytest.raises(AnchorError, match="line 2"):
        sink.checkpoints()


def test_directory_sink_objects_are_read_only_and_never_overwritten(tmp_path: Path) -> None:
    sink = DirectoryAnchorSink(tmp_path)
    sink.publish(cp("r1", 0))
    (obj,) = tmp_path.rglob("*.json")
    assert not os.access(obj, os.W_OK)
    other = cp("r1", 1)
    target = tmp_path / DirectoryAnchorSink.object_name(other)
    target.write_text("squatted", encoding="utf-8")
    with pytest.raises(AnchorError, match="never overwritten"):
        sink.publish(other)


def test_directory_sink_refuses_a_checkpoint_filed_under_another_run(tmp_path: Path) -> None:
    sink = DirectoryAnchorSink(tmp_path)
    (tmp_path / "run-r2").mkdir()
    (tmp_path / "run-r2" / "x.json").write_text(cp("r1", 0).to_json(), encoding="utf-8")
    with pytest.raises(AnchorError, match="another run"):
        sink.checkpoints()


@pytest.mark.parametrize(
    "change",
    [
        {"format": "magister.checkpoint/2"},
        {"seq": True},
        {"seq": -1},
        {"head": "AB" * 32},
        {"sealed": 1},
        {"alg": "rsa"},
        {"sig": "xyz"},
        {"extra": 1},
    ],
)
def test_checkpoint_parsing_is_strict(change: dict[str, Any]) -> None:
    import json

    raw = json.loads(cp().to_json())
    raw.update(change)
    with pytest.raises(AnchorError):
        Checkpoint.from_json(json.dumps(raw))
    assert Checkpoint.from_json(cp().to_json()) == cp()


# ------------------------------------------------------------------ writing checkpoints


class FlakySink:
    def __init__(self, fail: int) -> None:
        self.fail = fail
        self.published: list[Checkpoint] = []

    def publish(self, checkpoint: Checkpoint) -> None:
        if self.fail:
            self.fail -= 1
            raise OSError("anchor storage unavailable")
        self.published.append(checkpoint)

    def checkpoints(self, run_id: str | None = None) -> list[Checkpoint]:
        return [c for c in self.published if run_id is None or c.run_id == run_id]


def write_run(store: Any, run_id: str = "r1", n: int = 4, *, key: bytes | None = HMAC_KEY) -> None:
    log = AuditLog(run_id, store, clock=SimClock(), key=key)
    log.append("run.started", "bob", line="x")
    for i in range(n):
        log.append("station.started", "agent:a", station=f"s{i}")
    log.append("run.completed", "magister", status="completed")


def test_checkpoints_at_cadence_and_at_seal() -> None:
    sink = FlakySink(0)
    store = AnchoredAuditStore(MemoryAuditStore(), sink, every=2)
    write_run(store)  # seqs 0..5, seal at 5
    assert [(c.seq, c.sealed) for c in sink.published] == [(1, False), (3, False), (5, True)]
    report = verify_with_anchors(store.records("r1"), sink.published, require_sealed=True)
    assert (report.anchored_seq, report.unanchored_tail, report.signed_by) == (5, 0, ())


def test_failed_publish_never_breaks_the_chain_and_is_retried() -> None:
    sink = FlakySink(fail=1)
    store = AnchoredAuditStore(MemoryAuditStore(), sink, every=2)
    write_run(store)
    assert store.failed_publishes == 1
    verify_records(store.records("r1"), key=HMAC_KEY, require_sealed=True)
    assert [c.seq for c in sink.published] == [2, 3, 5]  # seq 1 failed, retried at seq 2


def test_a_seal_is_retried_before_giving_up() -> None:
    sink = FlakySink(fail=2)
    store = AnchoredAuditStore(MemoryAuditStore(), sink)  # seal only, 3 attempts
    write_run(store)
    assert store.failed_publishes == 2
    assert [c.seq for c in sink.published] == [5]


def test_a_seal_that_was_not_anchored_fails_until_reanchored() -> None:
    class SealOutage(FlakySink):
        def publish(self, checkpoint: Checkpoint) -> None:
            if checkpoint.sealed and self.fail:
                self.fail -= 1
                raise OSError("anchor storage unavailable")
            self.published.append(checkpoint)

    sink = SealOutage(fail=3)
    store = AnchoredAuditStore(MemoryAuditStore(), sink, every=3)
    write_run(store)  # seq 2 anchored, the seal (seq 5) not
    records = store.records("r1")
    # Failing even without require_sealed: a sealed run must have its seal anchored.
    with pytest.raises(AuditIntegrityError, match="sealed but its end is not anchored"):
        verify_with_anchors(records, sink.published)
    store.checkpoint_now("r1")
    verify_with_anchors(records, sink.published, require_sealed=True)


def test_an_interrupt_from_the_sink_keeps_the_run_pending() -> None:
    class Interrupting(FlakySink):
        def publish(self, checkpoint: Checkpoint) -> None:
            if not self.published and checkpoint.seq == 1:
                self.published.append(checkpoint)  # mark that we interrupted once
                raise KeyboardInterrupt
            super().publish(checkpoint)

    sink = Interrupting(0)
    store = AnchoredAuditStore(MemoryAuditStore(), sink, every=2)
    log = AuditLog("r1", store, clock=SimClock())
    log.append("run.started", "bob", line="x")
    with pytest.raises(KeyboardInterrupt):
        log.append("station.started", "agent:a", station="s")
    log = AuditLog("r1", store, clock=SimClock())  # a host resumes from the store
    log.append("station.started", "agent:a", station="t")  # pending: published now
    assert [c.seq for c in sink.published] == [1, 2]


def test_a_checkpoint_that_misstates_the_seal_fails() -> None:
    store = MemoryAuditStore()
    write_run(store)
    records = store.records("r1")
    lie = replace(make_checkpoint(records[-1]), sealed=False)
    with pytest.raises(AuditIntegrityError, match="misstates the seal"):
        verify_with_anchors(records, [lie])


def test_records_of_another_run_under_a_run_id_fail() -> None:
    store = MemoryAuditStore()
    write_run(store, "r2")
    records = store.records("r2")
    with pytest.raises(AuditIntegrityError, match="belong to another run"):
        verify_with_anchors(records, [make_checkpoint(records[-1])], run_id="r1")


def test_directory_sink_ignores_interrupted_temporary_files(tmp_path: Path) -> None:
    sink = DirectoryAnchorSink(tmp_path)
    sink.publish(cp("r1", 0))
    (tmp_path / "run-r1" / ".tmp-1-2-x.partial").write_text("", encoding="utf-8")
    assert sink.checkpoints() == [cp("r1", 0)]
    assert not next(iter(tmp_path.rglob("*.partial"))).read_text()


def test_engine_runs_unchanged_on_an_anchored_store(tmp_path: Path) -> None:
    sink = FileAnchorSink(tmp_path / "anchors.jsonl")
    store = AnchoredAuditStore(SqliteAuditStore(tmp_path / "audit.db"), sink, every=3)
    engine = Engine(
        {"draft": draft, "publish": publish},
        llm=SimulatedLLM({"draft": ["text"]}),
        audit_store=store,
        clock=SimClock(),
        simulated=True,
    )
    run = engine.start(LineDef.from_yaml(TOY_LINE), triggered_by=BOB, initial={"topic": "t"})
    assert run.pending_gate is not None
    engine.decide(run, run.pending_gate.id, principal=ALICE, decision=Decision.APPROVE)
    run.audit.verify()
    verify_with_anchors(run.audit.records(), sink.checkpoints(), require_sealed=True)
    store.close()


# ------------------------------------------------------------------ signing


@pytest.fixture
def signer() -> Ed25519Signer:
    pytest.importorskip("cryptography")
    return Ed25519Signer.generate()


def test_signed_checkpoint_verifies_and_covers_every_field(signer: Ed25519Signer) -> None:
    store = MemoryAuditStore()
    write_run(store)
    good = make_checkpoint(store.records("r1")[-1], signer)
    pub = CheckpointKey.from_bytes(signer.public_key_pem())
    assert good.alg == "ed25519" and good.key_id == signer.key_id == pub.key_id
    assert pub.verify(good)
    changes: list[dict[str, Any]] = [
        {"seq": 4},
        {"head": H},
        {"sealed": False},
        {"ts": "x"},
        {"run_id": "r"},
    ]
    for change in changes:
        assert not pub.verify(replace(good, **change))


def test_keys_load_from_pem_hex_and_a_secrets_provider(signer: Ed25519Signer) -> None:
    from cryptography.hazmat.primitives import serialization

    pem = signer.private_key_pem()
    assert Ed25519Signer.from_bytes(pem).key_id == signer.key_id
    raw = signer._key.private_bytes(  # the 32-byte seed, as hex
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
    )
    assert Ed25519Signer.from_bytes(raw.hex().encode()).key_id == signer.key_id

    from magister.secrets import Secret

    class Provider:  # an ADR 0021 SecretsProvider
        name = "test"

        def get(self, name: str) -> Secret | None:
            return Secret(pem.decode()) if name == "AUDIT_SIGNING_KEY" else None

    assert Ed25519Signer.from_secrets_provider(Provider()).key_id == signer.key_id
    with pytest.raises(AnchorError, match="not found"):
        Ed25519Signer.from_secrets_provider(Provider(), "OTHER")
    with pytest.raises(AnchorError):
        Ed25519Signer.from_bytes(b"garbage")
    with pytest.raises(AnchorError):
        CheckpointKey.from_bytes(b"garbage")


def test_signer_never_shows_or_pickles_its_key(signer: Ed25519Signer) -> None:
    pem = signer.private_key_pem().decode()
    assert pem not in repr(signer) and signer.key_id in repr(signer)
    with pytest.raises(TypeError):
        pickle.dumps(signer)


def test_without_the_extra_signing_is_refused_and_anchoring_still_works(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in [m for m in sys.modules if m == "cryptography" or m.startswith("cryptography.")]:
        monkeypatch.setitem(sys.modules, name, None)
    monkeypatch.setitem(sys.modules, "cryptography", None)
    with pytest.raises(SigningUnavailable, match=r"magister\[signing\]"):
        Ed25519Signer.generate()
    with pytest.raises(SigningUnavailable):
        CheckpointKey.from_bytes(b"00" * 32)
    sink = FlakySink(0)
    store = AnchoredAuditStore(MemoryAuditStore(), sink)
    write_run(store)
    verify_with_anchors(store.records("r1"), sink.published, require_sealed=True)


# ------------------------------------------------------------------ tamper tests (CLI)


@pytest.fixture(params=sorted(SINKS))
def anchored_db(
    request: pytest.FixtureRequest, tmp_path: Path, signer: Ed25519Signer
) -> dict[str, Any]:
    db = tmp_path / "audit.db"
    sink = SINKS[request.param](tmp_path)
    store = AnchoredAuditStore(SqliteAuditStore(db), sink, signer=signer, every=2)
    write_run(store, "r1")
    write_run(store, "r2")
    store.close()
    (tmp_path / "hmac.key").write_bytes(HMAC_KEY)
    (tmp_path / "pub.pem").write_bytes(signer.public_key_pem())
    if isinstance(sink, FileAnchorSink):
        anchors = sink.path
    else:
        assert isinstance(sink, DirectoryAnchorSink)
        anchors = sink.root
    return {"db": db, "sink": sink, "anchors": str(anchors), "tmp": tmp_path}


def verify(env: dict[str, Any], *extra: str, pub: str = "pub.pem") -> int:
    tmp = env["tmp"]
    argv = ["audit", "verify", "--db", str(env["db"]), "--key-file", str(tmp / "hmac.key")]
    argv += ["--anchors", env["anchors"], "--public-key", str(tmp / pub), *extra]
    return main(argv)


def raw_sql(db: Path, *statements: str) -> None:
    conn = sqlite3.connect(db)
    conn.executescript("DROP TRIGGER audit_no_update; DROP TRIGGER audit_no_delete;")
    for statement in statements:
        conn.execute(statement)
    conn.commit()
    conn.close()


def test_untampered_chain_verifies_signed_and_anchored(
    anchored_db: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert verify(anchored_db, "--require-sealed") == 0
    out = capsys.readouterr().out
    assert out.count("OK") == 2 and "signed by" in out and "anchored to seq 5" in out


def test_tamper_edit_a_record(
    anchored_db: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    raw_sql(
        anchored_db["db"],
        "UPDATE audit SET record = replace(record, 's1', 'sX') WHERE run_id='r1' AND seq = 2",
    )
    assert verify(anchored_db) == 2
    assert "FAIL  r1" in capsys.readouterr().out


def test_tamper_truncate_the_tail(
    anchored_db: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    raw_sql(anchored_db["db"], "DELETE FROM audit WHERE run_id = 'r1' AND seq >= 4")
    # Without the anchors a truncated chain still links up (only --require-sealed notices)...
    plain = ["audit", "verify", "--db", str(anchored_db["db"]), "--run", "r1"]
    assert main(plain) == 0
    capsys.readouterr()
    # ...with them it fails even without --require-sealed.
    assert verify(anchored_db, "--run", "r1") == 2
    assert "truncated" in capsys.readouterr().out


def test_tamper_rewrite_the_whole_chain_with_a_valid_hmac(
    anchored_db: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    db: Path = anchored_db["db"]
    db.unlink()
    forged = SqliteAuditStore(db)  # the admin holds the HMAC key and rebuilds everything
    for run_id in ("r1", "r2"):
        log = AuditLog(run_id, forged, clock=SimClock(), key=HMAC_KEY)
        log.append("run.started", "mallory", line="x")
        log.append("run.completed", "magister", status="completed")
    forged.close()
    hmac_only = [
        "audit",
        "verify",
        "--db",
        str(db),
        "--key-file",
        str(anchored_db["tmp"] / "hmac.key"),
    ]
    assert main([*hmac_only, "--require-sealed"]) == 0  # HMAC alone cannot see it
    capsys.readouterr()
    assert verify(anchored_db) == 2
    out = capsys.readouterr().out
    assert out.count("FAIL") == 2 and ("truncated" in out or "rewritten" in out)


def test_tamper_rewrite_same_length_with_a_valid_hmac(
    anchored_db: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    db: Path = anchored_db["db"]
    db.unlink()
    forged = SqliteAuditStore(db)
    for run_id in ("r1", "r2"):
        log = AuditLog(run_id, forged, clock=SimClock(), key=HMAC_KEY)
        log.append("run.started", "mallory", line="x")
        for i in range(4):
            log.append("station.started", "agent:a", station=f"forged{i}")
        log.append("run.completed", "magister", status="completed")
    forged.close()
    assert verify(anchored_db, "--require-sealed") == 2
    out = capsys.readouterr().out
    assert out.count("FAIL") == 2 and "chain rewritten" in out


def test_tamper_rewrite_and_anchor_the_forgery_with_another_key(
    anchored_db: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    db: Path = anchored_db["db"]
    db.unlink()
    mallory = Ed25519Signer.generate()
    sink = anchored_db["sink"]
    forged = AnchoredAuditStore(SqliteAuditStore(db), sink, signer=mallory, every=2)
    write_run(forged, "r1", n=6)
    write_run(forged, "r2", n=6)
    forged.close()
    # The genuine checkpoints are still there and disagree; the forged ones fail the key.
    assert verify(anchored_db) == 2
    assert "not a given key" in capsys.readouterr().out


def test_tamper_forged_signature_under_the_real_key_id(
    anchored_db: dict[str, Any], capsys: pytest.CaptureFixture[str], signer: Ed25519Signer
) -> None:
    store = SqliteAuditStore(anchored_db["db"])
    last = store.records("r1")[-1]
    store.close()
    mallory = Ed25519Signer.generate()
    fake = make_checkpoint(last, mallory)
    fake = replace(fake, key_id=signer.key_id)
    anchored_db["sink"].publish(replace(fake, sig=mallory.sign(fake.payload()).hex()))
    assert verify(anchored_db, "--run", "r1") == 2
    assert "no valid signature" in capsys.readouterr().out


def test_tamper_wrong_public_key(
    anchored_db: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    other = Ed25519Signer.generate()
    (anchored_db["tmp"] / "other.pem").write_bytes(other.public_key_pem())
    assert verify(anchored_db, pub="other.pem") == 2
    assert "not a given key" in capsys.readouterr().out


def test_tamper_delete_a_whole_run(
    anchored_db: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    raw_sql(anchored_db["db"], "DELETE FROM audit WHERE run_id = 'r2'")
    assert verify(anchored_db) == 2
    assert "r2  anchored but missing from the database" in capsys.readouterr().out


def test_unanchored_run_fails_and_unsigned_checkpoints_fail_with_a_key(
    tmp_path: Path, signer: Ed25519Signer, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "audit.db"
    anchors = tmp_path / "a.jsonl"
    store = AnchoredAuditStore(SqliteAuditStore(db), FileAnchorSink(anchors))  # unsigned
    write_run(store, "anchored")
    write_run(store.inner, "loose")
    store.close()
    (tmp_path / "pub.pem").write_bytes(signer.public_key_pem())
    base = ["audit", "verify", "--db", str(db), "--anchors", str(anchors)]
    assert main([*base, "--run", "anchored"]) == 0
    assert "unsigned" in capsys.readouterr().out
    assert main([*base, "--run", "loose"]) == 2
    assert "no anchored checkpoint" in capsys.readouterr().out
    assert main([*base, "--run", "anchored", "--public-key", str(tmp_path / "pub.pem")]) == 2
    assert "is not signed" in capsys.readouterr().out


def test_key_rotation_needs_every_signing_key(tmp_path: Path, signer: Ed25519Signer) -> None:
    sink = FileAnchorSink(tmp_path / "a.jsonl")
    old = AnchoredAuditStore(MemoryAuditStore(), sink, signer=signer, every=2)
    write_run(old)
    new_signer = Ed25519Signer.generate()
    AnchoredAuditStore(old.inner, sink, signer=new_signer).checkpoint_now("r1")
    keys = [CheckpointKey.from_bytes(s.public_key_pem()) for s in (signer, new_signer)]
    report = verify_with_anchors(old.records("r1"), sink.checkpoints(), public_keys=keys)
    assert set(report.signed_by) == {signer.key_id, new_signer.key_id}
    with pytest.raises(AuditIntegrityError, match="not a given key"):
        verify_with_anchors(old.records("r1"), sink.checkpoints(), public_keys=keys[1:])


def test_cli_keygen_anchor_and_verify(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pytest.importorskip("cryptography")
    secrets_dir, pub = tmp_path / "secrets", tmp_path / "k.pub"
    secrets_dir.mkdir()
    keygen = ["audit", "keygen", "--secrets-dir", str(secrets_dir), "--public", str(pub)]
    assert main(keygen) == 0
    assert (secrets_dir / "AUDIT_SIGNING_KEY").exists()
    assert main(keygen) == 1  # never overwrites
    db = tmp_path / "audit.db"
    store = SqliteAuditStore(db)
    write_run(store, "old", key=None)  # a chain written before anchoring existed
    store.close()
    anchors = tmp_path / "anchors"
    anchors.mkdir()
    argv = ["audit", "anchor", "--db", str(db), "--anchors", str(anchors)]
    argv += ["--secrets-dir", str(secrets_dir), "--allow-unchecked-permissions"]
    assert main(argv) == 2  # decision A: no earlier checkpoint needs --first-anchor
    assert "--first-anchor" in capsys.readouterr().out
    assert main([*argv, "--first-anchor"]) == 0
    out = capsys.readouterr().out
    assert "ANCHORED  old  seq 5" in out and "vouches for the chain as it is now" in out
    check = ["audit", "verify", "--db", str(db), "--anchors", str(anchors)]
    assert main([*check, "--public-key", str(pub), "--require-sealed"]) == 0


def test_cli_refuses_bad_anchor_arguments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "audit.db"
    store = SqliteAuditStore(db)
    write_run(store)
    store.close()
    base = ["audit", "verify", "--db", str(db)]
    with pytest.raises(SystemExit):
        main([*base, "--public-key", "x.pem"])
    assert main([*base, "--anchors", str(tmp_path / "missing.jsonl")]) == 1
    bad = tmp_path / "bad.jsonl"
    bad.write_text("garbage\n", encoding="utf-8")
    assert main([*base, "--anchors", str(bad)]) == 2
    assert "FAIL  anchors" in capsys.readouterr().out


def test_tamper_a_deleted_run_replaced_by_a_copy_of_another(
    anchored_db: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    db: Path = anchored_db["db"]
    conn = sqlite3.connect(db)
    conn.executescript("DROP TRIGGER audit_no_delete; DROP TRIGGER audit_sequence;")
    conn.execute("DELETE FROM audit WHERE run_id = 'r1'")
    conn.execute("INSERT INTO audit SELECT 'r1', seq, record FROM audit WHERE run_id = 'r2'")
    conn.commit()
    conn.close()
    assert verify(anchored_db, "--require-sealed") == 2
    assert "FAIL  r1  the records stored as run r1 belong to another run" in capsys.readouterr().out


def test_label_says_when_signatures_were_not_checked(anchored_db: dict[str, Any]) -> None:
    store = SqliteAuditStore(anchored_db["db"])
    records = store.records("r1")
    store.close()
    with pytest.raises(UncheckedSignatures):  # decision B
        verify_with_anchors(records, anchored_db["sink"].checkpoints("r1"))
    report = verify_with_anchors(
        records, anchored_db["sink"].checkpoints("r1"), allow_unchecked_signatures=True
    )
    assert "signatures not checked" in report.label()


def test_cli_signed_checkpoints_without_a_key_exit_3(
    tmp_path: Path, signer: Ed25519Signer, capsys: pytest.CaptureFixture[str]
) -> None:
    """The probe of the second review: a checkpoint signed by an unrelated key used to pass."""
    db, anchors = tmp_path / "audit.db", tmp_path / "a.jsonl"
    stranger = Ed25519Signer.generate()
    store = AnchoredAuditStore(SqliteAuditStore(db), FileAnchorSink(anchors), signer=stranger)
    write_run(store, key=None)
    store.close()
    base = ["audit", "verify", "--db", str(db), "--anchors", str(anchors)]
    assert main(base) == 3
    assert "pass --public-key, or --no-signature-check" in capsys.readouterr().out
    assert main([*base, "--no-signature-check"]) == 0
    assert "signatures not checked" in capsys.readouterr().out
    (tmp_path / "pub.pem").write_bytes(signer.public_key_pem())
    assert main([*base, "--public-key", str(tmp_path / "pub.pem")]) == 2  # the real key
    capsys.readouterr()
    raw_sql(db, "DELETE FROM audit WHERE seq >= 3")  # tampering outranks missing keys
    assert main(base) == 2


def test_cli_anchor_refuses_what_it_should_not_vouch_for(
    tmp_path: Path, signer: Ed25519Signer, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "audit.db"
    store = SqliteAuditStore(db)
    write_run(store, "r1", key=b"another-key")
    store.close()
    (tmp_path / "hmac.key").write_bytes(HMAC_KEY)
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    key_file = secrets_dir / "AUDIT_SIGNING_KEY"
    key_file.write_bytes(signer.private_key_pem())
    os.chmod(key_file, 0o600)
    anchors = tmp_path / "a.jsonl"
    argv = ["audit", "anchor", "--db", str(db), "--anchors", str(anchors)]
    argv += ["--secrets-dir", str(secrets_dir), "--first-anchor", "--allow-unchecked-permissions"]
    assert main([*argv, "--key-file", str(tmp_path / "hmac.key")]) == 2  # wrong HMAC
    assert "no valid signature" in capsys.readouterr().out
    assert main(argv) == 0  # no key given: anchored
    assert main(argv) == 0
    assert "already" in capsys.readouterr().out
    # a rewritten chain is disowned by its earlier checkpoint: never re-anchored
    raw_sql(db, "DELETE FROM audit WHERE seq >= 3")
    conn = sqlite3.connect(db)
    conn.close()
    store = SqliteAuditStore(db)
    log = AuditLog("r1", store, clock=SimClock(), key=b"another-key")
    for i in range(3):
        log.append("station.started", "agent:a", station=f"other{i}")
    store.close()
    assert main(argv) == 2
    assert "rewritten" in capsys.readouterr().out


def test_cli_keygen_leaves_no_lone_private_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("cryptography")
    priv = tmp_path / "AUDIT_SIGNING_KEY"
    pub = str(tmp_path / "no" / "k.pub")
    assert main(["audit", "keygen", "--secrets-dir", str(tmp_path), "--public", pub]) == 1
    assert not priv.exists()
    assert "cannot write the key pair" in capsys.readouterr().err


def test_non_ed25519_keys_are_refused_cleanly(tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    pub = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    with pytest.raises(AnchorError, match="not an Ed25519"):
        Ed25519Signer.from_bytes(pem)
    with pytest.raises(AnchorError, match="not an Ed25519"):
        CheckpointKey.from_bytes(pub)


def test_cli_anchor_without_earlier_checkpoint_needs_first_anchor(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Decision A: the probe of the second review laundered a rewritten, HMAC-valid chain."""
    db, anchors = tmp_path / "audit.db", tmp_path / "a.jsonl"
    store = SqliteAuditStore(db)
    log = AuditLog("r1", store, clock=SimClock(), key=HMAC_KEY)  # rewritten by the key holder
    log.append("run.started", "mallory", line="x")
    log.append("run.completed", "magister", status="completed")
    store.close()
    (tmp_path / "hmac.key").write_bytes(HMAC_KEY)
    argv = ["audit", "anchor", "--db", str(db), "--anchors", str(anchors)]
    argv += ["--key-file", str(tmp_path / "hmac.key")]
    assert main(argv) == 2
    assert "no earlier checkpoint" in capsys.readouterr().out
    assert not anchors.exists() or FileAnchorSink(anchors).checkpoints() == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_cli_signing_key_with_loose_permissions_is_refused(
    tmp_path: Path, signer: Ed25519Signer, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "audit.db"
    store = SqliteAuditStore(db)
    write_run(store)
    store.close()
    key_file = tmp_path / "AUDIT_SIGNING_KEY"
    key_file.write_bytes(signer.private_key_pem())
    os.chmod(key_file, 0o644)
    argv = ["audit", "anchor", "--db", str(db), "--anchors", str(tmp_path / "a.jsonl")]
    assert main([*argv, "--secrets-dir", str(tmp_path), "--first-anchor"]) == 1
    assert "chmod 600" in capsys.readouterr().err


class Outage(FlakySink):
    def __init__(self) -> None:
        super().__init__(0)
        self.down = False

    def publish(self, checkpoint: Checkpoint) -> None:
        if self.down:
            raise OSError("anchor storage unavailable")
        self.published.append(checkpoint)


def test_a_seal_that_cannot_be_anchored_writes_a_sealed_alert_chain() -> None:
    """Decision C: visible (alert chain, flag, metric), never the Andon; retried later."""
    sink = Outage()
    store = AnchoredAuditStore(MemoryAuditStore(), sink, audit_key=HMAC_KEY)
    sink.down = True
    write_run(store, "r1")
    assert store.unanchored_seals["r1"] == 5  # the alert's own seal is listed too
    alert_id = "anchoring-alert-r1-5"
    alert = store.records(alert_id)
    assert [r.type for r in alert] == ["run.started", "audit.anchor_failed", "run.ended"]
    assert alert[0].data["run"] == "r1" and alert[0].data["head"] == store.records("r1")[-1].hash
    verify_records(alert, key=HMAC_KEY, require_sealed=True)
    assert alert_id in store.run_ids() and len(store.run_ids()) == 2  # no alert about an alert
    sink.down = False
    write_run(store, "r2")  # later appends retry what failed, one pending run at a time
    write_run(store, "r3")
    assert store.unanchored_seals == {}
    for run_id in store.run_ids():
        verify_with_anchors(
            store.records(run_id), sink.published, key=HMAC_KEY, require_sealed=True
        )
