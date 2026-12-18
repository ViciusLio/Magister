"""Identity: token digests, constant-time lookup, sessions, rate limit, keys, bind checks."""

from __future__ import annotations

import hashlib
import io
import os
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from magister.cli import main as cli
from magister.principals import Principal, Role
from magister.server import config as cfgmod
from magister.server.auth import FailureLimiter, SessionStore
from magister.server.config import (
    ConfigError,
    ServerConfig,
    TokenDirectory,
    check_bind,
    constant_time_equals,
    hash_token,
    is_loopback,
    load_audit_key,
    load_config,
)

from .conftest import TOKENS, Server, bearer, config_data

PROTECTED = [
    ("GET", "/api/v1/runs"),
    ("GET", "/api/v1/lines"),
    ("GET", "/api/v1/gates"),
    ("GET", "/api/v1/andon"),
    ("GET", "/api/v1/session"),
    ("GET", "/api/v1/audit/verify"),
    ("POST", "/api/v1/runs"),
    ("POST", "/api/v1/andon"),
    ("GET", "/metrics"),
]


@pytest.mark.parametrize(("method", "path"), PROTECTED)
def test_missing_token_is_401_with_the_error_format(server: Server, method: str, path: str) -> None:
    res = server.client.request(method, path, json={} if method == "POST" else None)
    assert res.status_code == 401
    assert res.json() == {"error": {"code": "unauthenticated", "message": "not signed in"}}


def test_invalid_token_is_refused_and_never_echoed(server: Server) -> None:
    secret = "fake-but-unknown-token-1234567890abcdef"
    for header in (f"Bearer {secret}", secret, f"Basic {secret}", "Bearer "):
        res = server.client.get("/api/v1/runs", headers={"Authorization": header})
        assert res.status_code == 401
        assert secret not in res.text
    res = server.client.post("/api/v1/session", json={"token": secret})
    assert res.status_code == 401 and secret not in res.text
    assert "set-cookie" not in res.headers


def test_validation_errors_never_echo_the_token(server: Server) -> None:
    res = server.client.post("/api/v1/session", json={"token": "x" * 600})  # too long
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "invalid_request"
    assert "xxxx" not in res.text


def test_bearer_token_authenticates(server: Server) -> None:
    res = server.client.get("/api/v1/session", headers=bearer("vera"))
    assert res.status_code == 200
    body = res.json()
    assert body["principal"] == {"id": "vera", "kind": "human", "role": "validator"}
    assert body["auth"] == "bearer" and body["csrf_token"] is None
    assert body["permissions"] == ["decide_gate"]


def test_session_cookie_is_http_only_strict_and_secure_over_https(server: Server) -> None:
    res = server.client.post("/api/v1/session", json={"token": TOKENS["marco"]})
    assert res.status_code == 200
    cookie = res.headers["set-cookie"]
    assert cookie.startswith("__Host-magister_session=")
    lowered = cookie.lower()
    assert "httponly" in lowered and "samesite=strict" in lowered and "secure" in lowered
    assert "path=/" in lowered and "domain" not in lowered
    assert TOKENS["marco"] not in res.text  # the token is not echoed back
    me = server.client.get("/api/v1/session").json()
    assert me["auth"] == "session" and me["principal"]["id"] == "marco"
    assert me["csrf_token"] == res.json()["csrf_token"]


def test_cookie_is_not_secure_on_plain_http_loopback(make_server: Any) -> None:
    srv = make_server()
    srv.client.base_url = "http://127.0.0.1:8000"
    res = srv.client.post("/api/v1/session", json={"token": TOKENS["marco"]})
    cookie = res.headers["set-cookie"]
    assert cookie.startswith("magister_session=")
    assert "httponly" in cookie.lower() and "samesite=strict" in cookie.lower()
    assert "secure" not in cookie.lower()


def test_sign_out_needs_csrf_and_ends_the_session(server: Server) -> None:
    csrf = server.login("vera")
    assert server.client.delete("/api/v1/session").status_code == 403
    assert (
        server.client.delete("/api/v1/session", headers={"X-CSRF-Token": csrf}).status_code == 204
    )
    server.client.cookies.clear()
    assert server.client.get("/api/v1/session").status_code == 401


def test_new_sign_in_replaces_the_old_session(server: Server) -> None:
    server.login("vera")
    old = dict(server.client.cookies)
    server.login("vera")
    server.client.cookies.clear()
    for name, value in old.items():
        server.client.cookies.set(name, value)
    assert server.client.get("/api/v1/session").status_code == 401


def test_auth_failures_are_rate_limited_per_client(make_server: Any) -> None:
    srv = make_server(auth_failure_limit=3)
    for _ in range(3):
        bad = srv.client.get("/api/v1/runs", headers={"Authorization": "Bearer wrong"})
        assert bad.status_code == 401
    # Further failures from that address are answered 429 ...
    res = srv.client.post("/api/v1/session", json={"token": "still-wrong"})
    assert res.status_code == 429 and res.json()["error"]["code"] == "rate_limited"
    assert srv.client.get("/api/v1/runs", headers={"Authorization": "Bearer x"}).status_code == 429
    # ... but a correct token is never refused because of them (no lockout, review M2).
    assert srv.client.get("/api/v1/runs", headers=bearer("anna")).status_code == 200
    assert srv.client.post("/api/v1/session", json={"token": TOKENS["anna"]}).status_code == 200


def test_other_authorization_schemes_are_ignored_not_counted(make_server: Any) -> None:
    srv = make_server(auth_failure_limit=2)
    srv.login("marco")
    for _ in range(10):  # what a browser sends for http://user:pass@host/ URLs
        res = srv.client.get("/api/v1/session", headers={"Authorization": "Basic eDp5"})
        assert res.status_code == 200 and res.json()["principal"]["id"] == "marco"
    srv.client.cookies.clear()
    assert (
        srv.client.get("/api/v1/runs", headers={"Authorization": "Basic eDp5"}).status_code == 401
    )
    bad = srv.client.get("/api/v1/runs", headers={"Authorization": "Bearer wrong"})
    assert bad.status_code == 401  # the Basic headers were not counted as failures


def test_sessions_are_capped_per_principal_and_only_for_people(make_server: Any) -> None:
    srv = make_server()
    srv.login("marco")
    marco = dict(srv.client.cookies)
    other = srv.client.__class__(srv.client.app, base_url=srv.client.base_url)
    for _ in range(50):  # another principal opening many sessions evicts only their own
        other.cookies.clear()
        assert other.post("/api/v1/session", json={"token": TOKENS["vera"]}).status_code == 200
    store = srv.client.app.state.magister.sessions
    assert len(store._sessions) == 1 + 5
    srv.client.cookies.clear()
    for name, value in marco.items():
        srv.client.cookies.set(name, value)
    assert srv.client.get("/api/v1/session").json()["principal"]["id"] == "marco"
    for kind in ("bot", "ci"):  # agents and systems use Bearer tokens, never cookie sessions
        res = other.post("/api/v1/session", json={"token": TOKENS[kind]})
        assert res.status_code == 403 and "set-cookie" not in res.headers


def test_polling_does_not_keep_a_session_alive() -> None:
    now = [0.0]
    sessions = SessionStore(idle_seconds=10, max_age_seconds=100, clock=lambda: now[0])
    sid, _ = sessions.create(Principal.human("x", Role.MANAGER))
    for _ in range(5):
        now[0] += 3
        assert sessions.get(sid, touch=False) is not None or now[0] >= 10
    assert sessions.get(sid, touch=False) is None  # 15 s idle: polls did not extend it


def test_poll_header_reaches_the_session_store(server: Server) -> None:
    server.login("vera")
    store = server.client.app.state.magister.sessions  # type: ignore[attr-defined]
    session = next(iter(store._sessions.values()))
    seen = session.last_seen
    time.sleep(0.01)
    server.client.get("/api/v1/runs", headers={"X-Magister-Poll": "1"})
    assert session.last_seen == seen
    server.client.get("/api/v1/runs")
    assert session.last_seen > seen


def test_limiter_window_and_session_expiry() -> None:
    now = [0.0]
    limiter = FailureLimiter(limit=2, window_seconds=10, clock=lambda: now[0])
    limiter.record_failure("a")
    limiter.record_failure("a")
    assert limiter.blocked("a") and not limiter.blocked("b")
    now[0] = 11
    assert not limiter.blocked("a")
    sessions = SessionStore(idle_seconds=5, max_age_seconds=8, clock=lambda: now[0])
    sid, _ = sessions.create(Principal.human("x", Role.MANAGER))
    now[0] += 4
    assert sessions.get(sid) is not None
    now[0] += 4  # 8s old: past the absolute limit even though it was used recently
    assert sessions.get(sid) is None
    assert sessions.get("") is None and sessions.get("x" * 500) is None


# ------------------------------------------------------------------ token digests
def test_hash_token_is_sha256_hex() -> None:
    assert hash_token("abc") == hashlib.sha256(b"abc").hexdigest()


def test_constant_time_equals() -> None:
    assert constant_time_equals("abc", "abc")
    assert not constant_time_equals("abc", "abd")
    assert not constant_time_equals("abc", "abcd")
    assert not constant_time_equals("", "a")


def test_lookup_compares_with_every_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = ServerConfig.model_validate(config_data())
    directory = TokenDirectory(cfg.principals)
    calls: list[tuple[str, str]] = []

    def counting(a: str, b: str) -> bool:
        calls.append((a, b))
        return a == b

    monkeypatch.setattr(cfgmod, "constant_time_equals", counting)
    found = directory.lookup(TOKENS["anna"])  # the first entry: no early exit
    assert found is not None and found.id == "anna"
    assert len(calls) == len(cfg.principals)
    calls.clear()
    assert directory.lookup("unknown-token") is None
    assert len(calls) == len(cfg.principals)
    assert directory.lookup("") is None and directory.lookup("x" * 600) is None


def _write(tmp_path: Path, data: Any) -> Path:
    path = tmp_path / "server.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_config_stores_digests_only(tmp_path: Path) -> None:
    good = config_data()
    cfg = load_config(_write(tmp_path, good))
    assert {p.id for p in cfg.principal_list()} == {"anna", "vera", "hugo", "marco", "bot", "ci"}
    plain = config_data()
    plain["principals"][0]["token_sha256"] = TOKENS["anna"]  # a token instead of its digest
    with pytest.raises(ConfigError) as err:
        load_config(_write(tmp_path, plain))
    assert TOKENS["anna"] not in str(err.value)  # values are never echoed


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["principals"].append(dict(d["principals"][0], token_sha256="a" * 64)),
        lambda d: d["principals"].append(dict(d["principals"][1], id="other")),
        lambda d: d["principals"][0].pop("role"),
        lambda d: d["principals"][4].update(role="validator"),
        lambda d: d["principals"][0].update(kind="robot"),
        lambda d: d.update(unknown_option=True),
        lambda d: d.update(public_origin="https://example.org/path"),
        lambda d: d.update(principals=[]),
    ],
)
def test_invalid_configs_are_refused(tmp_path: Path, mutate: Any) -> None:
    data = config_data()
    mutate(data)
    with pytest.raises(ConfigError):
        load_config(_write(tmp_path, data))


def test_config_file_errors(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(tmp_path / "missing.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("principals: [", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(bad)
    bad.write_text("- a list", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(bad)


# -------------------------------------------------------------------- audit key
def test_audit_key_from_env_or_file(tmp_path: Path) -> None:
    cfg = ServerConfig.model_validate(config_data())
    assert load_audit_key(cfg, {"MAGISTER_AUDIT_KEY": "e" * 40}) == b"e" * 40
    with pytest.raises(ConfigError, match="no audit key"):
        load_audit_key(cfg, {})
    with pytest.raises(ConfigError, match="at least 32"):
        load_audit_key(cfg, {"MAGISTER_AUDIT_KEY": "short"})
    key = tmp_path / "audit.key"
    key.write_bytes(b"f" * 40 + b"\n")
    key.chmod(0o600)
    cfg = load_config(_write(tmp_path, config_data(audit_key_file="audit.key")))
    assert load_audit_key(cfg, {}) == b"f" * 40
    with pytest.raises(ConfigError, match="not both"):
        load_audit_key(cfg, {"MAGISTER_AUDIT_KEY": "e" * 40})
    if os.name == "posix":
        key.chmod(0o644)
        with pytest.raises(ConfigError, match="chmod 600"):
            load_audit_key(cfg, {})
    missing = load_config(_write(tmp_path, config_data(audit_key_file="nope.key")))
    with pytest.raises(ConfigError, match="cannot read"):
        load_audit_key(missing, {})


# ------------------------------------------------------------------------ CLI
def test_hash_token_reads_stdin(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(TOKENS["vera"] + "\n"))
    assert cli(["serve", "--hash-token"]) == 0
    assert capsys.readouterr().out.strip() == hash_token(TOKENS["vera"])
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    assert cli(["serve", "--hash-token"]) == 2


def test_hash_token_generates_a_token_on_a_terminal(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr("sys.stdin", Tty())
    assert cli(["serve", "--hash-token"]) == 0
    out = capsys.readouterr().out
    token = out.split("token:")[1].split()[0]
    assert len(token) >= 32 and hash_token(token) in out


@pytest.mark.parametrize(
    "extra",
    [
        {"public_origin": "http://example.org"},
        {"public_origin": "https://example.org", "cookie_secure": False},
        {"public_origin": "http://192.168.1.10:8000"},
    ],
)
def test_a_non_loopback_origin_is_remote_mode_and_needs_https(extra: dict[str, Any]) -> None:
    # Review M3: whatever the bind address, a public origin other machines reach is HTTPS only.
    with pytest.raises(ValueError):
        ServerConfig.model_validate(config_data(**extra))
    assert ServerConfig.model_validate(config_data(public_origin="https://example.org")).remote
    assert not ServerConfig.model_validate(
        config_data(public_origin="http://127.0.0.1:8000")
    ).remote
    assert not ServerConfig.model_validate(config_data()).remote


def test_remote_origin_turns_on_proxy_headers_even_on_loopback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn

    seen: dict[str, Any] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw, app=app))
    monkeypatch.setenv("MAGISTER_AUDIT_KEY", "g" * 40)
    path = _write(
        tmp_path,
        config_data(workspace_dir=str(tmp_path / "ws"), public_origin="https://example.org"),
    )
    assert cli(["serve", "--config", str(path), "--db", str(tmp_path / "a.db")]) == 0
    assert seen["host"] == "127.0.0.1" and seen["proxy_headers"] is True
    seen["app"].state.magister.room.store.close()


def test_loopback_detection() -> None:
    for host in ("127.0.0.1", "localhost", "::1", "[::1]", "127.0.0.2", "LOCALHOST"):
        assert is_loopback(host), host
    for host in ("0.0.0.0", "::", "192.168.1.10", "example.org", "localhost.evil.com", ""):
        assert not is_loopback(host), host


def test_non_loopback_bind_is_refused(tmp_path: Path, capsys: Any) -> None:
    path = _write(tmp_path, config_data())
    assert cli(["serve", "--host", "0.0.0.0", "--config", str(path)]) == 2
    assert "refusing to bind" in capsys.readouterr().err
    # --allow-remote alone is not enough: the TLS proxy's https origin must be configured.
    assert cli(["serve", "--host", "0.0.0.0", "--allow-remote", "--config", str(path)]) == 2
    assert "public_origin" in capsys.readouterr().err
    plain = _write(tmp_path, config_data(public_origin="http://example.org"))
    assert cli(["serve", "--host", "0.0.0.0", "--allow-remote", "--config", str(plain)]) == 2
    local = ServerConfig.model_validate(config_data(public_origin="http://localhost:8000"))
    with pytest.raises(ConfigError):  # a loopback origin is not a proxy for other machines
        check_bind("0.0.0.0", allow_remote=True, config=local)
    ok = ServerConfig.model_validate(config_data(public_origin="https://example.org"))
    check_bind("0.0.0.0", allow_remote=True, config=ok)
    check_bind("127.0.0.1", allow_remote=False, config=ok)


def test_serve_starts_uvicorn_on_loopback_with_one_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn

    seen: dict[str, Any] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw, app=app))
    monkeypatch.setenv("MAGISTER_AUDIT_KEY", "g" * 40)
    path = _write(tmp_path, config_data(workspace_dir=str(tmp_path / "ws")))
    db = tmp_path / "audit.db"
    assert cli(["serve", "--config", str(path), "--db", str(db)]) == 0
    assert seen["host"] == "127.0.0.1" and seen["workers"] == 1
    assert seen["server_header"] is False and db.exists()
    seen["app"].state.magister.room.store.close()


def test_serve_needs_a_config_and_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    assert cli(["serve"]) == 2
    monkeypatch.delenv("MAGISTER_AUDIT_KEY", raising=False)
    path = _write(tmp_path, config_data())
    assert cli(["serve", "--config", str(path), "--db", str(tmp_path / "a.db")]) == 2
    assert "no audit key" in capsys.readouterr().err
