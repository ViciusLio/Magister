"""CSRF, origin and host checks, security headers, body limits, telemetry hygiene."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from .conftest import BASE, TOKENS, Server, bearer


def test_cookie_requests_that_change_state_need_the_csrf_token(server: Server) -> None:
    csrf = server.login("marco")
    body = {"line": "toy"}
    missing = server.client.post("/api/v1/runs", json=body)
    assert missing.status_code == 403 and missing.json()["error"]["code"] == "csrf"
    wrong = server.client.post("/api/v1/runs", json=body, headers={"X-CSRF-Token": "x" + csrf})
    assert wrong.status_code == 403
    ok = server.client.post("/api/v1/runs", json=body, headers={"X-CSRF-Token": csrf})
    assert ok.status_code == 201
    # Another session's CSRF token is not valid for this one.
    other = server.client.post("/api/v1/session", json={"token": TOKENS["anna"]}).json()
    server.login("marco")
    stolen = server.client.post(
        "/api/v1/runs", json=body, headers={"X-CSRF-Token": other["csrf_token"]}
    )
    assert stolen.status_code == 403
    # Reading needs no CSRF token.
    assert server.client.get("/api/v1/runs").status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://localhost"},  # same host, other scheme: another origin
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
    ],
)
def test_cross_origin_state_changes_are_refused(server: Server, headers: dict[str, str]) -> None:
    csrf = server.login("marco")
    res = server.client.post(
        "/api/v1/runs", json={"line": "toy"}, headers={**headers, "X-CSRF-Token": csrf}
    )
    assert res.status_code == 403 and res.json()["error"]["code"] == "cross_origin"
    # Also before sign-in (login CSRF) and with a bearer token.
    login = server.client.post("/api/v1/session", json={"token": TOKENS["vera"]}, headers=headers)
    assert login.status_code == 403
    res = server.client.post(
        "/api/v1/runs", json={"line": "toy"}, headers={**headers, **bearer("marco")}
    )
    assert res.status_code == 403


def test_same_origin_requests_pass(server: Server) -> None:
    csrf = server.login("marco")
    res = server.client.post(
        "/api/v1/runs",
        json={"line": "toy"},
        headers={"Origin": BASE, "Sec-Fetch-Site": "same-origin", "X-CSRF-Token": csrf},
    )
    assert res.status_code == 201


def test_unexpected_host_is_refused(server: Server) -> None:
    for host in ("evil.example", "127.0.0.1.evil.example", "localhost.evil.example:443"):
        res = server.client.get("/healthz", headers={"Host": host})
        assert res.status_code == 400, host
    assert server.client.get("/healthz", headers={"Host": "127.0.0.1:8000"}).status_code == 200
    assert server.client.get("/healthz", headers={"Host": "[::1]:8000"}).status_code == 200


def test_public_origin_host_is_accepted_when_configured(make_server: Any) -> None:
    srv = make_server(public_origin="https://magister.example.org")
    ok = srv.client.get("/healthz", headers={"Host": "magister.example.org"})
    assert ok.status_code == 200
    assert "strict-transport-security" in ok.headers  # a non-loopback origin is remote mode
    res = srv.client.post(
        "/api/v1/session",
        json={"token": TOKENS["vera"]},
        headers={"Host": "magister.example.org", "Origin": "https://magister.example.org"},
    )
    assert res.status_code == 200 and "secure" in res.headers["set-cookie"].lower()


@pytest.mark.parametrize("path", ["/", "/static/app.js", "/healthz", "/api/v1/runs", "/nope"])
def test_security_headers_everywhere(server: Server, path: str) -> None:
    res = server.client.get(path, headers={"Origin": "https://evil.example"})
    csp = res.headers["content-security-policy"]
    for directive in (
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
    ):
        assert directive in csp
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp and "*" not in csp
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["referrer-policy"] == "no-referrer"
    assert res.headers["x-frame-options"] == "DENY"
    assert "access-control-allow-origin" not in res.headers  # no CORS at all
    assert "server" not in res.headers
    if path.startswith("/api/") or path == "/healthz":
        assert res.headers["cache-control"] == "no-store"


def test_cors_preflight_is_not_answered_permissively(server: Server) -> None:
    res = server.client.options(
        "/api/v1/runs",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )
    assert "access-control-allow-origin" not in res.headers


def test_body_size_is_limited(make_server: Any) -> None:
    srv = make_server(max_body_bytes=2048)
    big = '{"token": "' + "a" * 5000 + '"}'
    res = srv.client.post(
        "/api/v1/session", content=big, headers={"Content-Type": "application/json"}
    )
    assert res.status_code == 413 and res.json()["error"]["code"] == "too_large"

    def chunks() -> Iterator[bytes]:  # no Content-Length: chunked transfer
        yield b'{"token": "'
        for _ in range(10):
            yield b"a" * 500
        yield b'"}'

    res = srv.client.post(
        "/api/v1/session", content=chunks(), headers={"Content-Type": "application/json"}
    )
    assert res.status_code == 413


def test_deeply_nested_json_is_a_client_error(server: Server) -> None:
    run = server.start()
    nested = "[" * 50_000 + "]" * 50_000
    res = server.client.post(
        f"/api/v1/runs/{run['id']}/gates/x/decision",
        content=nested,
        headers={**bearer("vera"), "Content-Type": "application/json"},
    )
    assert 400 <= res.status_code < 500


def test_errors_have_one_format(server: Server) -> None:
    res = server.client.get("/api/v1/runs/nope-123", headers=bearer("vera"))
    assert res.status_code == 404 and set(res.json()["error"]) == {"code", "message"}
    res = server.client.get("/api/v1/runs/bad id!", headers=bearer("vera"))
    assert res.status_code in (404, 422) and "error" in res.json()
    res = server.client.post("/api/v1/runs", json={"line": "nope"}, headers=bearer("marco"))
    assert res.status_code == 404 and res.json()["error"]["code"] == "not_found"
    res = server.client.post("/api/v1/runs", json={"line": "toy", "x": 1}, headers=bearer("marco"))
    assert res.status_code == 422 and res.json()["error"]["code"] == "invalid_request"


def test_openapi_is_published_and_swagger_ui_is_off(server: Server) -> None:
    spec = server.client.get("/api/v1/openapi.json").json()
    assert "/api/v1/runs/{run_id}/gates/{request_id}/decision" in spec["paths"]
    assert "DecisionIn" in spec["components"]["schemas"]
    assert server.client.get("/docs").status_code == 404
    assert server.client.get("/redoc").status_code == 404


def test_health_is_public_and_metrics_need_auth_and_hold_no_ids(server: Server) -> None:
    assert server.client.get("/healthz").json() == {"status": "ok"}
    run = server.start()
    assert server.client.get("/metrics").status_code == 401
    text = server.client.get("/metrics", headers=bearer("marco")).text
    assert 'magister_live_runs{status="awaiting_gate"} 1' in text
    assert "magister_pending_gates 1" in text
    assert run["id"] not in text and "marco" not in text


def test_spans_carry_no_tokens_payloads_or_people(
    server: Server, spans: InMemorySpanExporter
) -> None:
    csrf = server.login("marco")
    run = server.start()
    server.decide(run["id"], "vera", "reject", note="SECRET-NOTE please redo")
    server.client.get("/api/v1/runs", headers={"Authorization": "Bearer wrong-token-zzz"})
    http = [
        s
        for s in spans.get_finished_spans()
        if s.instrumentation_scope is not None and s.instrumentation_scope.name == "magister.server"
    ]
    assert http, "API requests produce spans"
    routes = {s.attributes.get("http.route") for s in http if s.attributes}
    assert "/api/v1/runs/{run_id}/gates/{request_id}/decision" in routes
    allowed = {"http.request.method", "http.route", "http.response.status_code"}
    for span in http:
        assert set(span.attributes or {}) <= allowed
    dump = repr([(s.name, dict(s.attributes or {})) for s in spans.get_finished_spans()])
    for secret in (*TOKENS.values(), "wrong-token-zzz", csrf, "SECRET-NOTE", "marco", "vera"):
        assert secret not in dump
