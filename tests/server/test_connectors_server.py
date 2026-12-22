"""ADR 0031 through the Control Room: a line with no Python saves an approved Markdown file in a
real folder. Two people, simulated answers, a synthetic document."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from magister import SqliteAuditStore, verify_records
from magister.audit import sha256_hex
from magister.cli import main as cli
from magister.server.app import app_from_config, create_app, yaml_lines
from magister.server.config import ConfigError, ServerConfig, load_config
from magister.server.demo import DemoMode, enable_demo
from magister.server.story import build_story
from magister.state import SqliteRunStateStore

from .conftest import AUDIT_KEY, BASE, Server, bearer, config_data

EXAMPLE = Path(__file__).parents[2] / "examples" / "document-brief"
LINE = EXAMPLE / "document-brief.line.yaml"
ANSWER = {
    "title": "Library opening hours",
    "summary": "The library opens at nine.\nIt closes at *seven*.",
    "open_points": ["Who has the keys?", "# not a heading"],
}


class Site:
    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path
        self.db, self.work = tmp_path / "audit.db", tmp_path / "work"
        self.out = tmp_path / "approved"
        self.line = tmp_path / "document-brief.line.yaml"
        self.answers = tmp_path / "answers.yaml"
        self.work.mkdir()
        self.out.mkdir()
        self.line.write_bytes(LINE.read_bytes())
        self.answers.write_text(yaml.safe_dump({"brief": [json.dumps(ANSWER)] * 3}), "utf-8")
        self.closers: list[Callable[[], None]] = []

    def connector(self, **extra: Any) -> dict[str, Any]:
        base = {
            "kind": "folder",
            "label": "Approved document briefs",
            "write": str(self.out),
            "lines": ["document_brief"],
        }
        return {"results": {**base, **extra}}

    def data(self, **extra: Any) -> dict[str, Any]:
        base = {
            "persist_runs": True,
            "workspace_dir": str(self.work),
            "line_files": [{"file": str(self.line), "answers": str(self.answers)}],
            "lines": ["document_brief"],
            "connectors": self.connector(),
        }
        return config_data(**{**base, **extra})

    def boot(self, demo: bool = False, **extra: Any) -> Server:
        cfg = ServerConfig.model_validate(self.data(**extra))
        lines = {k: v for k, v in yaml_lines(cfg, set()).items() if k in (cfg.lines or ())}
        store, state = SqliteAuditStore(self.db), SqliteRunStateStore(self.db)
        self.closers += [store.close, state.close]
        app = create_app(
            cfg,
            audit_key=AUDIT_KEY,
            store=store,
            lines=lines,
            workspace_dir=self.work,
            state_store=state,
            demo=demo,
            protected=[self.db],
        )
        self.closers.append(app.state.magister.room.connectors.close)
        return Server(TestClient(app, base_url=BASE), self.db, self.work, store)

    def files(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in self.out.iterdir()}


@pytest.fixture
def site(tmp_path: Path) -> Iterator[Site]:
    made = Site(tmp_path)
    yield made
    os.chmod(made.out, stat.S_IRWXU)
    for close in made.closers:
        close()


def start(server: Server, who: str = "marco") -> str:
    up = server.client.post(
        "/api/v1/uploads",
        content=b"The library opens at nine and closes at seven.",
        params={"line": "document_brief", "name": "hours.txt"},
        headers={**bearer(who), "Content-Type": "text/plain"},
    )
    assert up.status_code in (200, 201), up.text
    res = server.client.post(
        "/api/v1/runs",
        json={"line": "document_brief", "uploads": [up.json()["upload_id"]]},
        headers=bearer(who),
    )
    assert res.status_code == 201, res.text
    rid = res.json()["id"]
    assert isinstance(rid, str)
    return rid


def decide(server: Server, rid: str, who: str, decision: str = "approve", **extra: Any) -> Any:
    gate = server.gate(rid, who)
    context = {a["id"]: a["content_sha256"] for a in gate["context"] if a["run_input"]}
    if decision == "approve" and "seen_writes_sha256" not in extra:
        extra["seen_writes_sha256"] = {w["station"]: w["write_sha256"] for w in gate["writes"]}
    return server.decide(rid, who, decision, seen_context_sha256=context, **extra)


def run_of(server: Server, rid: str) -> dict[str, Any]:
    body: dict[str, Any] = server.client.get(f"/api/v1/runs/{rid}", headers=bearer("anna")).json()
    return body


def release(server: Server, rid: str) -> dict[str, Any]:
    res = server.client.post(
        f"/api/v1/runs/{rid}/andon/release",
        json={"reason": "fixed", "confirm": True},
        headers=bearer("marco"),
    )
    assert res.status_code == 200, res.text
    body: dict[str, Any] = res.json()
    return body


# --------------------------------------------------------------------------- the whole way
def test_a_yaml_line_saves_what_a_second_person_approved(site: Site) -> None:
    server = site.boot()
    rid = start(server)
    [write] = server.gate(rid)["writes"]
    assert write["label"] == "Approved document briefs" and write["code"] is None
    assert sha256_hex(write["write"]) == write["write_sha256"]
    shown = write["content"].encode()
    assert hashlib.sha256(shown).hexdigest() == write["write"]["content_sha256"]
    assert str(site.out) not in json.dumps(server.gate(rid))
    assert site.files() == {}
    res = decide(server, rid, "vera")
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "completed"
    assert site.files() == {write["write"]["name"]: shown}  # and no temporary file
    assert b"\\# not a heading" in shown and b"closes at \\*seven\\*\\." in shown
    status = run_of(server, rid)["write"]
    assert status["state"] == "saved" and status["label"] == "Approved document briefs"
    digest = hashlib.sha256(shown).hexdigest()
    data = {r["type"]: r["data"] for r in server.records(rid)}
    assert data["gate.requested"]["writes"][0]["content_sha256"] == digest
    assert data["gate.decided"]["seen_writes_sha256"] == {"save": write["write_sha256"]}
    assert data["connector.intent"]["content_sha256"] == digest == status["content_sha256"]
    verify_records(server.store.records(rid), key=AUDIT_KEY, require_sealed=True)

    before = {p: p.stat().st_mtime_ns for p in site.out.iterdir()}
    again = start(server)  # the same bytes a second time: one file, not touched
    assert decide(server, again, "hugo").json()["status"] == "completed"
    assert {p: p.stat().st_mtime_ns for p in site.out.iterdir()} == before
    assert run_of(server, again)["write"]["outcome"] == "already_present"


def test_the_approval_needs_another_person_and_the_shown_file(site: Site) -> None:
    server = site.boot()
    rid = start(server, "anna")
    assert decide(server, rid, "anna").status_code == 403  # the starter
    assert decide(server, rid, "vera", seen_writes_sha256=None).status_code == 409
    assert decide(server, rid, "vera", seen_writes_sha256={"save": "0" * 64}).status_code == 409
    [artifact] = server.gate(rid)["artifacts"]
    edited = json.dumps({**ANSWER, "title": "Edited"})
    res = decide(server, rid, "vera", "edit", replacements={artifact["id"]: edited})
    assert res.json()["status"] == "awaiting_gate" and site.files() == {}
    assert decide(server, rid, "vera").status_code == 403  # the editor
    assert decide(server, rid, "hugo").json()["status"] == "completed"
    assert b"## title\n\nEdited\n" in next(iter(site.files().values()))


def test_a_file_that_is_already_there_is_never_touched(site: Site) -> None:
    server = site.boot()
    rid = start(server)
    name = server.gate(rid)["writes"][0]["write"]["name"]
    (site.out / name).write_bytes(b"someone's file")
    assert decide(server, rid, "vera").json()["status"] == "stopped"
    assert site.files() == {name: b"someone's file"}
    write = run_of(server, rid)["write"]
    assert (write["state"], write["code"], write["name"]) == ("failed", "conflict", name)
    (site.out / name).unlink()
    assert release(server, rid)["status"] == "completed"


# ----------------------------------------------------------------------- failure and restart
def deny(folder: Path) -> Callable[[], None]:
    """Take away the right to create files in the folder; returns how to give it back."""
    if sys.platform != "win32":
        if os.geteuid() == 0:
            pytest.skip("root ignores permissions")
        os.chmod(folder, 0o500)
        return lambda: os.chmod(folder, 0o700)
    everyone = "*S-1-1-0"

    def acl(*args: str) -> None:
        command = ["icacls", str(folder), *args]
        subprocess.run(command, check=True, capture_output=True)  # noqa: S603

    acl("/deny", f"{everyone}:(WD)")
    return lambda: acl("/remove:d", everyone)


def test_an_approved_result_is_saved_after_a_failure_and_a_restart(
    site: Site, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    server = site.boot()
    rid = start(server)
    give_back = deny(site.out)
    try:
        assert decide(server, rid, "vera").json()["status"] == "stopped"
        assert run_of(server, rid)["write"]["code"] == "permission_denied"
        with pytest.raises(ConfigError, match="'results': permission_denied"):
            site.boot()  # an unusable folder stops the start; the saved run waits
    finally:
        give_back()
    again = site.boot()
    run = run_of(again, rid)
    assert run["status"] == "stopped" and run["andon"]["reason"] == "connector_write_failed"
    assert release(again, rid)["status"] == "completed"
    assert len(site.files()) == 1
    records = again.store.records(rid)
    assert [r.type for r in records].count("gate.decided") == 1
    verify_records(records, key=AUDIT_KEY, require_sealed=True)
    everything = "".join(r.to_json() for r in records) + json.dumps(run_of(again, rid))
    for text in (everything, caplog.text):
        assert str(site.out) not in text and json.dumps(str(site.out))[1:-1] not in text


def test_a_save_the_audit_store_could_not_record_is_shown_and_reported_at_the_restart(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = site.boot()
    rid = start(server)
    real, broken = SqliteAuditStore.append, []

    def append(store: SqliteAuditStore, record: Any) -> None:
        if record.type == "connector.called":
            broken.append(True)
        if broken:
            raise OSError("disk I/O error")
        real(store, record)

    monkeypatch.setattr(SqliteAuditStore, "append", append)
    decide(server, rid, "vera")
    [name] = site.files()
    assert server.records(rid)[-1]["type"] == "connector.intent"
    assert run_of(server, rid)["write"]["state"] == "unresolved"  # not "being saved"
    monkeypatch.setattr(SqliteAuditStore, "append", real)

    server = site.boot()
    body = run_of(server, rid)
    assert body["status"] == "failed"
    assert (body["write"]["state"], body["write"]["name"]) == ("unresolved", name)
    records = server.store.records(rid)
    assert [r.type for r in records].count("connector.unresolved") == 1
    verify_records(records, key=AUDIT_KEY, require_sealed=True)
    assert list(site.files()) == [name]


@pytest.mark.skipif(os.name == "nt", reason="Windows: the server's handle refuses the removal")
def test_a_folder_removed_and_created_again_needs_a_restart(site: Site) -> None:
    server = site.boot()
    rid = start(server)
    keep = site.root / "moved"
    site.out.rename(keep)
    assert decide(server, rid, "vera").json()["status"] == "stopped"
    assert run_of(server, rid)["write"]["code"] == "target_missing"
    site.out.mkdir()
    assert release(server, rid)["status"] == "stopped"
    assert run_of(server, rid)["write"]["code"] == "target_changed"
    again = site.boot()
    assert release(again, rid)["status"] == "completed"
    assert len(site.files()) == 1 and not list(keep.iterdir())


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_on_windows_the_folder_cannot_be_replaced_while_the_server_runs(site: Site) -> None:
    site.boot()
    with pytest.raises(PermissionError):
        site.out.rename(site.root / "moved")
    with pytest.raises(PermissionError):
        site.out.rmdir()


# ------------------------------------------------------------------------- the server's start
def refuse(site: Site, match: str, **extra: Any) -> None:
    with pytest.raises(ConfigError, match=match) as caught:
        site.boot(**extra)
    assert str(site.root) not in str(caught.value)


def test_the_server_refuses_connectors_it_cannot_trust(site: Site) -> None:
    refuse(site, "'document_brief'.*'results'", connectors={})
    refuse(site, "'document_brief'.*'results'", connectors=site.connector(lines=["other"]))
    both = site.connector(lines=["document_brief", "document_brief_live"])
    refuse(site, "'results'.*'document_brief'.*'document_brief_live'", connectors=both)
    refuse(site, "target_missing", connectors=site.connector(write=str(site.root / "none")))
    refuse(site, "absolute", connectors=site.connector(write="approved"))
    refuse(site, "network", connectors=site.connector(write="\\\\server\\share"))
    for bad in (site.root, site.work):
        refuse(site, "overlaps", connectors=site.connector(write=str(bad)))
    twice = {**site.connector(), "more": site.connector(lines=["other"])["results"]}
    refuse(site, "'more'.*overlaps", connectors=twice)
    refuse(site, "demo", demo=True)
    server = site.boot()
    with pytest.raises(ConfigError, match="demo"):
        enable_demo(server.client.app, DemoMode())  # type: ignore[arg-type]


def test_a_missing_gate_is_refused_when_the_server_loads_the_line(site: Site) -> None:
    line = yaml.safe_load(site.line.read_text("utf-8"))
    line["stations"] = [s for s in line["stations"] if s["kind"] != "gate"]
    site.line.write_text(yaml.safe_dump(line), "utf-8")
    refuse(site, "no earlier gate reviews")


@pytest.mark.parametrize(
    "extra",
    [
        {"kind": "s3"},
        {"label": ""},
        {"label": "two\nlines"},
        {"lines": []},
        {"lines": ["../x"]},
        {"max_write_bytes": 256 * 1024 + 1},
        {"max_write_bytes": 0},
        {"secret": "x"},
    ],
)
def test_the_connector_section_is_strict(site: Site, extra: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        ServerConfig.model_validate(site.data(connectors=site.connector(**extra)))
    with pytest.raises(ValueError):
        ServerConfig.model_validate(site.data(connectors={"../x": site.connector()["results"]}))


def write_config(site: Site, folder: Path | None = None, **extra: Any) -> Path:
    path = (folder or site.root) / "server.yaml"
    path.write_text(yaml.safe_dump(site.data(**extra)), "utf-8")
    return path


def test_a_folder_holding_the_config_or_the_database_is_refused(site: Site) -> None:
    inside = write_config(site, site.out)
    env = {"MAGISTER_AUDIT_KEY": "k" * 40}
    with pytest.raises(ConfigError, match="overlaps"):
        app_from_config(load_config(inside), db=site.db, environ=env, remote=False)
    outside = load_config(write_config(site))
    with pytest.raises(ConfigError, match="overlaps"):
        app_from_config(outside, db=site.out / "audit.db", environ=env, remote=False)


def test_the_published_example_is_the_line_of_the_adr_and_its_answers_fit(site: Site) -> None:
    adr = (Path(__file__).parents[2] / "docs/adr/0031-connector-contract.md").read_text("utf-8")
    block = next(b for b in adr.split("```yaml\n") if b.startswith("name: document_brief"))
    assert yaml.safe_load(block.split("```")[0]) == yaml.safe_load(LINE.read_text("utf-8"))
    site.answers.write_bytes((EXAMPLE / "document-brief.answers.yaml").read_bytes())
    server = site.boot()
    rid = start(server)
    assert decide(server, rid, "vera", "reject", note="say which days").status_code == 200
    assert decide(server, rid, "vera").json()["status"] == "completed"
    assert b"Monday to Friday" in next(iter(site.files().values()))


# ------------------------------------------------------------------------------ command line
def test_connectors_check_lists_leftovers_and_deletes_nothing(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    left = site.out / ".magister-00ff.tmp"
    left.write_bytes(b"approved text")
    config = str(write_config(site))
    assert cli(["connectors", "check", "--config", config]) == 0
    out = capsys.readouterr().out
    assert "results: OK" in out and ".magister-00ff.tmp (13 bytes)" in out
    assert str(site.out) not in out and list(site.out.iterdir()) == [left]
    missing = site.connector(write=str(site.root / "none"))
    assert (
        cli(["connectors", "check", "--config", str(write_config(site, connectors=missing))]) == 1
    )
    err = capsys.readouterr().err
    assert "target_missing" in err and "none" not in err
    assert cli(["connectors", "check", "--config", str(site.root / "nothing.yaml")]) == 2


def test_magister_check_accepts_the_line_and_magister_run_refuses_it(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli(["check", str(site.line)]) == 0
    assert "through connector 'results'" in capsys.readouterr().out
    assert cli(["run", str(site.line), "--as", "marco", "--answers", str(site.answers)]) != 0
    assert "two people" in capsys.readouterr().err


# ------------------------------------------------------------------------------- the story
@pytest.mark.parametrize("lang", ["en", "it"])
def test_the_story_tells_what_happened_to_the_file(site: Site, lang: str) -> None:
    server = site.boot()
    rid = start(server)
    name = server.gate(rid)["writes"][0]["write"]["name"]
    (site.out / name).write_bytes(b"other")
    decide(server, rid, "vera")
    (site.out / name).unlink()
    release(server, rid)
    room = server.client.app.state.magister.room  # type: ignore[attr-defined]
    run = room.run(rid)
    story = build_story(room.summary(run), run.audit.records(), line=run.line, lang=lang)
    told = [n for n in story.narration if n.type.startswith("connector.")]
    assert [n.tone for n in told] == ["system", "bad", "system", "ok"]
    assert "conflict" in told[1].text and name in told[0].text
    assert any("conflict" in n.text for n in story.narration if n.type == "andon.pulled")
