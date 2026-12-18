"""The Control Room through a pluggable identity provider (ADR 0021).

The default (token digests) must behave exactly as before: the existing auth tests cover that.
These tests drive the trusted-header provider through HTTP: a session and CSRF token are
opened from the proxy's header, the header is believed only from the proxy's address, and a
change of person at the proxy ends the old session.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from magister import SqliteAuditStore
from magister.server.app import app_from_config, create_app
from magister.server.config import ConfigError, ServerConfig
from magister.server.identity import build_identity
from magister.server.identity_config import IdentityConfig

from .conftest import AUDIT_KEY, BASE, TOKENS, bearer, config_data, toy_lines

HEADER = "X-Forwarded-Email"
PROXY = ("127.0.0.1", 40000)
ELSEWHERE = ("10.0.0.9", 40000)
MakeClient = Callable[..., TestClient]


@pytest.fixture
def make_client(tmp_path: Path) -> Iterator[MakeClient]:
    stores: list[SqliteAuditStore] = []

    def make(*, client: tuple[str, int] = PROXY, header_mode: bool = True) -> TestClient:
        extra = (
            {
                "identity": {
                    "provider": "trusted_header",
                    "header": HEADER,
                    "trusted_proxies": ["127.0.0.1"],
                }
            }
            if header_mode
            else {}
        )
        cfg = ServerConfig.model_validate(config_data(**extra))
        store = SqliteAuditStore(tmp_path / "audit.db")
        stores.append(store)
        identity = build_identity(
            cfg.identity, cfg.principals, bind_host="127.0.0.1", peer_is_direct=True, environ={}
        )
        app = create_app(
            cfg,
            audit_key=AUDIT_KEY,
            store=store,
            lines=toy_lines(),
            workspace_dir=tmp_path,
            identity=identity,
        )
        return TestClient(app, base_url=BASE, client=client)

    yield make
    for store in stores:
        store.close()


def test_header_opens_a_session_with_a_csrf_token(make_client: MakeClient) -> None:
    client = make_client()
    res = client.get("/api/v1/session", headers={HEADER: "vera"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["principal"]["id"] == "vera" and body["auth"] == "session"
    assert body["csrf_token"]
    assert any(c.startswith("__Host-magister_session") for c in client.cookies)


def test_changes_need_the_session_csrf_token(make_client: MakeClient) -> None:
    client = make_client()
    pull = {"reason": "testing the cord", "confirm": True}
    res = client.post("/api/v1/andon", json=pull, headers={HEADER: "marco"})
    assert res.status_code == 403 and res.json()["error"]["code"] == "csrf"
    csrf = client.get("/api/v1/session", headers={HEADER: "marco"}).json()["csrf_token"]
    res = client.post("/api/v1/andon", json=pull, headers={HEADER: "marco", "X-CSRF-Token": csrf})
    assert res.status_code == 200, res.text


def test_reads_work_on_the_header_alone(make_client: MakeClient) -> None:
    client = make_client()
    assert client.get("/api/v1/runs", headers={HEADER: "anna"}).status_code == 200


def test_header_from_another_address_is_ignored(make_client: MakeClient) -> None:
    client = make_client(client=ELSEWHERE)
    assert client.get("/api/v1/session", headers={HEADER: "anna"}).status_code == 401
    assert client.get("/api/v1/runs", headers={HEADER: "anna"}).status_code == 401


def test_header_for_someone_unlisted_or_an_agent_is_refused(make_client: MakeClient) -> None:
    client = make_client()
    for who in ("mallory", "bot", "ci"):
        assert client.get("/api/v1/session", headers={HEADER: who}).status_code == 401


def test_a_new_person_at_the_proxy_ends_the_old_session(make_client: MakeClient) -> None:
    client = make_client()
    csrf = client.get("/api/v1/session", headers={HEADER: "anna"}).json()["csrf_token"]
    res = client.get("/api/v1/session", headers={HEADER: "vera"})
    assert res.json()["principal"]["id"] == "vera"
    # Anna's CSRF token does not carry over to the next person at the proxy.
    res = client.post(
        "/api/v1/andon",
        json={"reason": "x", "confirm": True},
        headers={HEADER: "marco", "X-CSRF-Token": csrf},
    )
    assert res.status_code == 403


def test_tokens_still_work_and_a_wrong_one_is_not_rescued(make_client: MakeClient) -> None:
    client = make_client(client=ELSEWHERE)
    assert client.get("/api/v1/runs", headers=bearer("bot")).status_code == 200
    wrong = {"Authorization": "Bearer " + "wrong-" * 10, HEADER: "anna"}
    proxy_client = make_client()
    assert proxy_client.get("/api/v1/runs", headers=wrong).status_code == 401
    res = proxy_client.post("/api/v1/session", json={"token": TOKENS["vera"]})
    assert res.status_code == 200 and res.json()["principal"]["id"] == "vera"


def test_default_tokens_mode_ignores_the_header(make_client: MakeClient) -> None:
    client = make_client(header_mode=False)
    assert client.get("/api/v1/session", headers={HEADER: "anna"}).status_code == 401
    assert client.get("/api/v1/runs", headers={HEADER: "anna"}).status_code == 401


def test_a_token_with_a_lone_surrogate_never_reaches_the_provider(make_client: MakeClient) -> None:
    # Hashing such a token raises UnicodeEncodeError (the provider now answers None, see the
    # contract tests); over HTTP the request model already refuses it with a 422.
    body = '{"token": "abc' + chr(92) + 'ud800def"}'  # the JSON escape for a lone surrogate
    for header_mode in (False, True):
        client = make_client(header_mode=header_mode)
        res = client.post(
            "/api/v1/session", content=body, headers={"Content-Type": "application/json"}
        )
        assert res.status_code == 422, res.text


def test_app_from_config_refuses_header_mode_without_a_proxy_list(tmp_path: Path) -> None:
    cfg = ServerConfig.model_validate(
        config_data(identity={"provider": "trusted_header", "header": HEADER})
    )
    for host in ("127.0.0.1", "0.0.0.0", None):  # loopback is never implied
        with pytest.raises(ConfigError, match="trusted_proxies"):
            app_from_config(cfg, db=tmp_path / "a.db", remote=True, bind_host=host)


def test_identity_section_is_off_by_default() -> None:
    assert ServerConfig.model_validate(config_data()).identity == IdentityConfig()
    with pytest.raises(ValueError):
        ServerConfig.model_validate(config_data(identity={"provider": "oidc"}))


def test_a_failed_header_claim_ends_the_session(make_client: MakeClient) -> None:
    # Review finding 1: an unlisted person (or a header sent twice) at the proxy must not be
    # served as the session's previous owner.
    for bad in ([(HEADER, "mallory@example.org")], [(HEADER, "marco"), (HEADER, "marco")]):
        client = make_client()
        csrf = client.get("/api/v1/session", headers={HEADER: "marco"}).json()["csrf_token"]
        res = client.get("/api/v1/session", headers=bad)
        assert res.status_code == 401, res.text
        res = client.post(
            "/api/v1/andon",
            json={"reason": "x", "confirm": True},
            headers=[*bad, ("X-CSRF-Token", csrf)],
        )
        assert res.status_code == 401
        # The old session is gone, not just skipped: without a header it is not accepted.
        assert client.get("/api/v1/session").status_code == 401


def test_a_cross_site_navigation_cannot_replace_the_session(make_client: MakeClient) -> None:
    client = make_client()
    res = client.get("/api/v1/session", headers={HEADER: "vera", "Sec-Fetch-Site": "cross-site"})
    assert res.status_code == 403 and res.json()["error"]["code"] == "cross_origin"
    for site in ("same-origin", "none"):
        res = client.get("/api/v1/session", headers={HEADER: "vera", "Sec-Fetch-Site": site})
        assert res.status_code == 200, res.text


def test_serve_does_not_rewrite_the_peer_in_header_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn
    import yaml

    from magister.cli import main as cli

    seen: dict[str, object] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw, app=app))
    monkeypatch.setattr("magister.cli._port_unavailable", lambda host, port: None)
    monkeypatch.setenv("MAGISTER_AUDIT_KEY", "g" * 40)
    data = config_data(
        workspace_dir=str(tmp_path / "ws"),
        public_origin="https://example.org",
        identity={"provider": "trusted_header", "header": HEADER, "trusted_proxies": ["::1"]},
    )
    path = tmp_path / "server.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert cli(["serve", "--config", str(path), "--db", str(tmp_path / "a.db")]) == 0
    # Remote origin would turn proxy headers on; the trusted-header check needs the real peer.
    assert seen["proxy_headers"] is False
    app = seen["app"]
    app.state.magister.room.store.close()  # type: ignore[attr-defined]


def test_whoami_via_header_with_persist_runs(tmp_path: Path) -> None:
    # ADR 0013 + 0021: a session opened from the proxy's header reports persisted run state,
    # like one opened with a token.
    from magister.state import SqliteRunStateStore

    workspace = tmp_path / "work"
    workspace.mkdir()
    identity_cfg = {
        "provider": "trusted_header",
        "header": HEADER,
        "trusted_proxies": ["127.0.0.1"],
    }
    cfg = ServerConfig.model_validate(
        config_data(persist_runs=True, workspace_dir=str(workspace), identity=identity_cfg)
    )
    db = tmp_path / "audit.db"
    store, state = SqliteAuditStore(db), SqliteRunStateStore(db)
    try:
        app = create_app(
            cfg,
            audit_key=AUDIT_KEY,
            store=store,
            lines=toy_lines(),
            workspace_dir=workspace,
            state_store=state,
            identity=build_identity(
                cfg.identity, cfg.principals, bind_host="127.0.0.1", peer_is_direct=True, environ={}
            ),
        )
        client = TestClient(app, base_url=BASE, client=PROXY)
        res = client.get("/api/v1/session", headers={HEADER: "vera"})
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["principal"]["id"] == "vera" and body["auth"] == "session"
        assert body["csrf_token"] and body["run_state_persisted"] is True
        again = client.get("/api/v1/session", headers={HEADER: "vera"}).json()
        assert again["run_state_persisted"] is True
        signed = client.post("/api/v1/session", json={"token": TOKENS["anna"]}).json()
        assert signed["run_state_persisted"] is True
    finally:
        store.close()
        state.close()


def test_app_from_config_fails_closed_without_the_launcher_statement(tmp_path: Path) -> None:
    identity = {"provider": "trusted_header", "header": HEADER, "trusted_proxies": ["::1"]}
    cfg = ServerConfig.model_validate(config_data(identity=identity))
    with pytest.raises(ConfigError, match="magister serve"):
        app_from_config(cfg, db=tmp_path / "a.db", remote=False, bind_host="127.0.0.1")
    with pytest.raises(ConfigError, match="FORWARDED_ALLOW_IPS"):
        app_from_config(
            cfg,
            db=tmp_path / "a.db",
            remote=False,
            bind_host="127.0.0.1",
            peer_is_direct=True,
            environ={"FORWARDED_ALLOW_IPS": "*"},
        )
