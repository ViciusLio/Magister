"""Observer hooks (ADR 0029): payload, signature, address guard, delivery and audit records."""

from __future__ import annotations

import ast
import base64
import http.server
import json
import threading
import time
from collections.abc import Iterator, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, ClassVar

import pytest

from magister import (
    Decision,
    Engine,
    LineDef,
    LineDefinitionError,
    MemoryAuditStore,
    Principal,
    Role,
    RunStatus,
    SimulatedLLM,
    StationContext,
    verify_records,
)
from magister.audit import AuditRecord
from magister.hooks import (
    HookConfigError,
    HookDispatcher,
    HooksConfig,
    Transport,
    WebhookHook,
    _Event,
    _HookQueue,
    address_allowed,
    build_payload,
    check_url,
    decode_key,
    hooks_from_config,
    is_ip_literal,
    observe,
    sign,
    slack_text,
    verify_signature,
)
from magister.secrets import EnvSecretsProvider, Secret

from .conftest import ALICE, BOB

KEY_TEXT = "whsec_" + base64.b64encode(b"k" * 32).decode()  # test secret, obviously fake
MARKER = "ZZMARKERZZ"
FIXED = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)

LINE = """
name: toy
version: 1
budget_usd: 1.0
stations:
  - {id: draft, kind: agent, handler: draft}
  - {id: review, kind: gate, reviews: [draft], on_reject: draft, max_retries: 2}
  - {id: publish, kind: tool, handler: publish, inputs: [draft], side_effect: write}
"""


def draft(ctx: StationContext) -> dict[str, Any]:
    reply = ctx.llm.complete(system="You draft.", prompt=f"topic={ctx.initial['topic']}")
    return {"text": reply.text + MARKER, "feedback": ctx.feedback}


def publish(ctx: StationContext) -> dict[str, Any]:
    return {"published": ctx.inputs["draft"]["text"]}


class FakeTransport(Transport):
    """Records each request; answers from a script of statuses (or exceptions)."""

    def __init__(self, answers: list[Any] | None = None) -> None:
        super().__init__(frozenset({"hooks.example.org"}))
        self.answers = list(answers or [])
        self.sent: list[tuple[str, dict[str, str], bytes]] = []
        self.lock = threading.Lock()

    def post(self, url: str, headers: Mapping[str, str], body: bytes, timeout: float) -> int:
        with self.lock:
            self.sent.append((url, dict(headers), body))
            answer = self.answers.pop(0) if self.answers else 200
        if isinstance(answer, BaseException):
            raise answer
        return int(answer)


def hook(
    name: str = "approvals", events: tuple[str, ...] = ("gate.requested",), **kw: Any
) -> WebhookHook:
    return WebhookHook(
        name=name,
        url="https://hooks.example.org/magister",
        secret=Secret(KEY_TEXT),
        events=frozenset(events),
        **kw,
    )


def dispatcher(*hooks: WebhookHook, transport: Transport | None = None) -> HookDispatcher:
    return HookDispatcher(
        list(hooks) or [hook()],
        allowed_hosts={"hooks.example.org"},
        link_base="https://magister.example.org",
        transport=transport or FakeTransport(),
        sleep=lambda s: None,
    )


def engine_with(d: HookDispatcher | None) -> tuple[Engine, MemoryAuditStore]:
    store = MemoryAuditStore()
    eng = Engine(
        {"draft": draft, "publish": publish},
        llm=SimulatedLLM({"draft": ["first", "second", "third"]}),
        audit_store=observe(store, d) if d is not None else store,
        clock=lambda: FIXED,
        simulated=True,
        audit_key=b"a" * 32,
    )
    if d is not None:
        d.bind(eng)
    return eng, store


def bodies(t: FakeTransport) -> list[dict[str, Any]]:
    return [json.loads(b) for _, _, b in t.sent]


def control_records(eng: Engine, store: MemoryAuditStore) -> list[AuditRecord]:
    cid = eng.control_chain_id
    return store.records(cid) if cid else []


# ----------------------------------------------------------------- signature
def test_signature_matches_the_standard_webhooks_test_vector() -> None:
    key = decode_key("whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw")
    body = b'{"test": 2432232314}'
    got = sign(key, "msg_p5jXN8AQM9LWM0D4loKWxJek", 1614265330, body)
    assert got == "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="
    assert verify_signature(
        key, "msg_p5jXN8AQM9LWM0D4loKWxJek", "1614265330", body, got, now=1614265330
    )
    assert not verify_signature(
        key, "msg_p5jXN8AQM9LWM0D4loKWxJek", "1614265330", body, got, now=1614265330 + 301
    )


@pytest.mark.parametrize("bad", ["plain-secret", "whsec_!!!", "whsec_" + "a" * 8])
def test_secret_must_be_whsec_base64_and_long_enough(bad: str) -> None:
    with pytest.raises(HookConfigError) as exc:
        decode_key(bad)
    assert bad not in str(exc.value)


# ----------------------------------------------------------------- SSRF guard
@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "192.168.1.1",
        "172.16.0.1",
        "169.254.169.254",  # cloud metadata
        "100.64.0.1",  # CGNAT
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "::",
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",  # IPv4-mapped
        "::ffff:169.254.169.254",
        "::7f00:1",  # IPv4-compatible 127.0.0.1
        "::a00:1",  # IPv4-compatible 10.0.0.1
        "2002:7f00:1::1",  # 6to4 of 127.0.0.1
        "2002:a9fe:a9fe::1",  # 6to4 of 169.254.169.254
        "64:ff9b::7f00:1",  # NAT64 of 127.0.0.1
        "64:ff9b::a9fe:a9fe",  # NAT64 of 169.254.169.254
        "64:ff9b:1::1",  # local-use NAT64
        "2001:0:4136:e378:8000:63bf:80ff:fffe",  # Teredo, client 127.0.0.1 obfuscated
        "fe80::1%eth0",
        "not-an-address",
    ],
)
def test_non_global_and_wrapped_addresses_are_refused(address: str) -> None:
    assert not address_allowed(address)


@pytest.mark.parametrize("address", ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111"])
def test_global_addresses_are_accepted(address: str) -> None:
    assert address_allowed(address)


@pytest.mark.parametrize("host", ["127.0.0.1", "0x7f.1", "2130706433", "127.1", "[::1]", "1.2.3"])
def test_ip_literals_are_recognised(host: str) -> None:
    assert is_ip_literal(host)


@pytest.mark.parametrize("host", ["hooks.example.org", "bad.cafe", "a1b2.example"])
def test_names_are_not_literals(host: str) -> None:
    assert not is_ip_literal(host)


ALLOWED = frozenset({"hooks.example.org", "xn--bcher-kva.example", "ports.example.org:8443"})


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.example.org/x",  # http without allow_private
        "ftp://hooks.example.org/x",
        "https://user:pw@hooks.example.org/x",  # user info
        "https://hooks.example.org@evil.example/x",
        "https://127.0.0.1/x",  # IP literal
        "https://[::1]/x",
        "https://[fe80::1%25eth0]/x",  # zone id
        "https://0x7f.1/x",
        "https://hooks.example.org:444/x",  # a port not allowed
        "https://other.example.org/x",  # not in the allow-list
        "https://hooks.example.org/x#frag",
    ],
)
def test_urls_refused_by_the_static_checks(url: str) -> None:
    with pytest.raises(HookConfigError) as exc:
        check_url(url, allowed_hosts=ALLOWED)
    assert "user" not in str(exc.value) or "pw" not in str(exc.value)  # never echoes the URL


def test_host_normalisation_case_trailing_dot_and_idna() -> None:
    assert check_url("https://HOOKS.Example.ORG./x", allowed_hosts=ALLOWED).host == (
        "hooks.example.org"
    )
    assert check_url("https://bücher.example/x", allowed_hosts=ALLOWED).host == (
        "xn--bcher-kva.example"
    )
    target = check_url("https://ports.example.org:8443/x?a=1", allowed_hosts=ALLOWED)
    assert (target.port, target.path) == (8443, "/x?a=1")


def test_transport_refuses_a_name_that_resolves_to_a_private_address() -> None:
    t = Transport(frozenset({"hooks.example.org"}), resolver=lambda h, p: ["8.8.8.8", "10.0.0.5"])
    with pytest.raises(Exception) as exc:
        t.post("https://hooks.example.org/x", {}, b"{}", 2)
    assert getattr(exc.value, "outcome", "") == "refused_address"
    t.close()


def test_transport_bounds_a_resolver_that_hangs() -> None:
    gate = threading.Event()

    def slow(host: str, port: int) -> list[str]:
        gate.wait(5)
        return ["8.8.8.8"]

    t = Transport(frozenset({"hooks.example.org"}), resolver=slow)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        t.post("https://hooks.example.org/x", {}, b"{}", 1)
    assert time.monotonic() - started < 3
    gate.set()
    t.close()


def test_a_url_from_url_secret_gets_the_same_checks() -> None:
    cfg = HooksConfig.model_validate(
        {
            "allowed_hosts": ["hooks.slack.com"],
            "webhooks": [
                {
                    "name": "team",
                    "format": "slack",
                    "url_secret": "HOOK_URL",
                    "secret": "HOOK_KEY",
                    "events": ["gate.requested"],
                }
            ],
        }
    )
    env = EnvSecretsProvider({"HOOK_URL": "https://169.254.169.254/latest", "HOOK_KEY": KEY_TEXT})
    hooks = hooks_from_config(cfg, env)
    with pytest.raises(HookConfigError) as exc:
        HookDispatcher(hooks, allowed_hosts=cfg.allowed_hosts)
    assert "169.254" not in str(exc.value) and "team" in str(exc.value)


def test_config_requires_url_secret_for_slack_and_known_events() -> None:
    base: dict[str, Any] = {"allowed_hosts": ["hooks.example.org"]}
    with pytest.raises(ValueError):
        HooksConfig.model_validate(
            {
                **base,
                "webhooks": [
                    {
                        "name": "a",
                        "url": "https://hooks.example.org",
                        "secret": "S",
                        "format": "slack",
                        "events": ["gate.requested"],
                    }
                ],
            }
        )
    with pytest.raises(ValueError):
        HooksConfig.model_validate(
            {
                **base,
                "webhooks": [
                    {
                        "name": "a",
                        "url": "https://hooks.example.org",
                        "secret": "S",
                        "events": ["llm.call"],
                    }
                ],
            }
        )
    with pytest.raises(ValueError):
        HooksConfig.model_validate(
            {
                **base,
                "link_base": "https://u:p@magister.example.org",
                "webhooks": [
                    {
                        "name": "a",
                        "url": "https://hooks.example.org",
                        "secret": "S",
                        "events": ["gate.requested"],
                    }
                ],
            }
        )


def test_a_missing_secret_stops_construction_without_naming_a_value() -> None:
    cfg = HooksConfig.model_validate(
        {
            "allowed_hosts": ["hooks.example.org"],
            "webhooks": [
                {
                    "name": "a",
                    "url": "https://hooks.example.org/x",
                    "secret": "NOPE",
                    "events": ["gate.requested"],
                }
            ],
        }
    )
    with pytest.raises(HookConfigError, match="NOPE is not set"):
        hooks_from_config(cfg, EnvSecretsProvider({}))


# ----------------------------------------------------------------- engine integration
def run_to_gate(eng: Engine, *, initial: Mapping[str, Any] | None = None) -> Any:
    line = LineDef.from_yaml(LINE)
    return eng.start(
        line, triggered_by=BOB, initial=initial or {"topic": "apples"}, run_id="run-0123456789ab"
    )


def test_gate_requested_is_delivered_signed_with_ids_only() -> None:
    t = FakeTransport()
    d = dispatcher(transport=t)
    eng, store = engine_with(d)
    run = run_to_gate(eng)
    d.close(timeout=5)
    [(_, headers, body)] = t.sent
    p = json.loads(body)
    assert p["event"] == "gate.requested" and p["run_id"] == run.id
    assert p["request"] == run.pending_gate.id and p["gate"] == "review"
    assert p["url"] == f"https://magister.example.org/#/runs/{run.id}"
    assert p["line"] == "toy" and p["chain"] == run.id
    rec = next(r for r in run.audit.records() if r.type == "gate.requested")
    assert (p["event_seq"], p["event_hash"]) == (rec.seq, rec.hash)
    key = decode_key(KEY_TEXT)
    assert verify_signature(
        key,
        headers["webhook-id"],
        headers["webhook-timestamp"],
        body,
        headers["webhook-signature"],
        now=time.time(),
    )
    [delivered] = [r for r in control_records(eng, store) if r.type.startswith("hook.")]
    assert delivered.type == "hook.delivered"
    assert delivered.data["outcomes"] == ["http_200"] and delivered.data["attempts"] == 1
    assert delivered.data["chain"] == run.id and delivered.data["event_hash"] == rec.hash
    assert "url" not in json.dumps(delivered.data) and "example" not in json.dumps(delivered.data)
    cid = eng.control_chain_id
    assert cid is not None
    verify_records(store.records(cid), key=b"a" * 32)


def test_no_run_content_leaves_in_either_format() -> None:
    """Prediction 4: markers in every free-text field never reach a request body."""
    t = FakeTransport()
    events = ("gate.requested", "andon.pulled", "run.halted", "run.failed", "run.completed")
    d = dispatcher(hook("j", events), hook("s", events, format="slack"), transport=t)
    eng, _ = engine_with(d)
    run = run_to_gate(eng, initial={"topic": MARKER, "note": MARKER})
    eng.decide(
        run, run.pending_gate.id, principal=ALICE, decision=Decision.REJECT, note=f"reject {MARKER}"
    )
    eng.pull_andon(run, BOB, reason=f"stop {MARKER}")
    run2 = run_to_gate_id(eng, "run-0123456789ac")
    eng.decide(
        run2, run2.pending_gate.id, principal=ALICE, decision=Decision.APPROVE, note=f"ok {MARKER}"
    )
    d.close(timeout=5)
    assert t.sent
    for _, _, body in t.sent:
        assert MARKER not in body.decode()
    slack = [json.loads(b) for u, h, b in t.sent if "text" in json.loads(b)]
    assert slack and all(set(s) == {"text"} for s in slack)


def run_to_gate_id(eng: Engine, rid: str) -> Any:
    return eng.start(LineDef.from_yaml(LINE), triggered_by=BOB, initial={"topic": "x"}, run_id=rid)


def test_run_chains_are_identical_with_and_without_hooks() -> None:
    """Prediction 1 (with a fixed clock: a shared SimClock would also be read by the control
    chain's delivery records, which only shifts timestamps)."""

    def scripted(d: HookDispatcher | None) -> list[str]:
        eng, store = engine_with(d)
        run = run_to_gate(eng)
        eng.decide(run, run.pending_gate.id, principal=ALICE, decision=Decision.APPROVE)
        if d is not None:
            d.close(timeout=5)
        return [r.to_json() for r in store.records(run.id)]

    assert scripted(None) == scripted(dispatcher(hook(events=("gate.requested", "run.completed"))))


class Boom:
    def offer(self, record: AuditRecord) -> None:
        raise RuntimeError("observer bug")


def test_review_b2_a_raising_offer_cannot_damage_a_chain() -> None:
    store = MemoryAuditStore()
    eng = Engine(
        {"draft": draft, "publish": publish},
        llm=SimulatedLLM({"draft": ["first"]}),
        audit_store=observe(store, Boom()),  # type: ignore[arg-type]
        clock=lambda: FIXED,
        simulated=True,
    )
    run = run_to_gate(eng)
    eng.decide(run, run.pending_gate.id, principal=ALICE, decision=Decision.APPROVE)
    assert run.status is RunStatus.COMPLETED
    run.audit.verify()
    plain, _ = engine_with(None)
    ref = run_to_gate(plain)
    plain.decide(ref, ref.pending_gate.id, principal=ALICE, decision=Decision.APPROVE)
    assert [r.hash for r in store.records(run.id)] == [r.hash for r in ref.audit.records()]


def test_a_dead_receiver_costs_the_run_nothing_and_is_recorded() -> None:
    """Prediction 3."""
    t = FakeTransport([TimeoutError()] * 20)
    d = dispatcher(hook(events=("gate.requested", "run.completed")), transport=t)
    eng, store = engine_with(d)
    run = run_to_gate(eng)
    eng.decide(run, run.pending_gate.id, principal=ALICE, decision=Decision.APPROVE)
    assert run.status is RunStatus.COMPLETED
    d.close(timeout=5)
    failed = [r for r in control_records(eng, store) if r.type == "hook.failed"]
    assert [r.data["event"] for r in failed] == ["gate.requested", "run.completed"]
    assert all(r.data["outcomes"] == ["timeout"] * 3 for r in failed)
    assert d.failure(run.id) == "run.completed"


def test_retries_only_on_retryable_outcomes() -> None:
    t = FakeTransport([503, 429, 200, 404])
    d = dispatcher(hook(events=("gate.requested", "run.completed")), transport=t)
    eng, store = engine_with(d)
    run = run_to_gate(eng)
    eng.decide(run, run.pending_gate.id, principal=ALICE, decision=Decision.APPROVE)
    d.close(timeout=5)
    recs = [r for r in control_records(eng, store) if r.type.startswith("hook.")]
    assert [(r.type, r.data["outcomes"]) for r in recs] == [
        ("hook.delivered", ["http_503", "http_429", "http_200"]),
        ("hook.failed", ["http_404"]),
    ]
    ids = {h["webhook-id"] for _, h, _ in t.sent[:3]}
    assert len(ids) == 1  # the same delivery id on every retry


def test_a_global_andon_is_one_notification_and_halts_are_not_repeated() -> None:
    t = FakeTransport()
    d = dispatcher(hook(events=("andon.pulled", "run.halted")), transport=t)
    eng, _ = engine_with(d)
    runs = [run_to_gate_id(eng, f"run-0123456789a{i}") for i in range(3)]
    eng.pull_global_andon(BOB, reason=f"stop all {MARKER}")
    d.close(timeout=5)
    got = bodies(t)
    assert len(got) == 1, got
    assert got[0]["scope"] == "global" and got[0]["run_id"] is None
    assert got[0]["chain"] == eng.control_chain_id and got[0]["url"].endswith("/#/andon")
    assert all(r.status is RunStatus.STOPPED for r in runs)


def test_a_run_andon_is_notified_with_its_halt() -> None:
    t = FakeTransport()
    d = dispatcher(hook(events=("andon.pulled",)), transport=t)
    eng, _ = engine_with(d)
    run = run_to_gate(eng)
    eng.pull_andon(run, BOB, reason="check")
    d.close(timeout=5)
    [p] = bodies(t)
    assert (p["scope"], p["automatic"], p["run_id"]) == ("run", False, run.id)


def test_lines_filter_and_unlinkable_run_ids() -> None:
    t = FakeTransport()
    d = dispatcher(hook(lines=frozenset({"other"})), hook("all"), transport=t)
    eng, _ = engine_with(d)
    eng.start(
        LineDef.from_yaml(LINE), triggered_by=BOB, initial={"topic": "x"}, run_id="My Run <b>"
    )
    d.close(timeout=5)
    [p] = bodies(t)  # only the hook without a lines filter
    assert p["run_id"] is None and p["url"] is None and p["request"] is None


def test_queue_drops_oldest_non_gate_first() -> None:
    q = _HookQueue(3)

    def ev(seq: int, event: str) -> _Event:
        r = AuditRecord(seq, "t", "run-0123456789ab", "x", "a", {}, False, "p", "h")
        return _Event(r, event)

    q.put(ev(1, "gate.requested"))
    q.put(ev(2, "run.halted"))
    q.put(ev(3, "gate.requested"))
    q.put(ev(4, "gate.requested"))  # drops seq 2
    assert [e.record.seq for e in q.items] == [1, 3, 4]
    q.put(ev(5, "gate.requested"))  # only gates: drops the oldest
    assert [e.record.seq for e in q.items] == [3, 4, 5]
    assert q.take_drops() == {"run-0123456789ab": [2, 1, 2]}


def test_events_are_buffered_until_bind_and_nothing_is_written_before() -> None:
    t = FakeTransport()
    d = dispatcher(transport=t)
    store = MemoryAuditStore()
    eng = Engine(
        {"draft": draft, "publish": publish},
        llm=SimulatedLLM({"draft": ["a"]}),
        audit_store=observe(store, d),
        clock=lambda: FIXED,
        simulated=True,
    )
    run_to_gate(eng)
    time.sleep(0.2)
    assert t.sent == [] and eng.control_chain_id is None
    d.bind(eng)
    d.close(timeout=5)
    assert len(t.sent) == 1


def test_renotify_pending_sends_a_new_delivery_marked_renotify() -> None:
    t = FakeTransport()
    d = dispatcher(transport=t)
    eng, _ = engine_with(d)
    run = run_to_gate(eng)
    assert d.renotify_pending(eng.runs()) == 1
    d.close(timeout=5)
    first, again = t.sent
    assert json.loads(again[2])["renotify"] is True and json.loads(first[2])["renotify"] is False
    assert first[1]["webhook-id"] != again[1]["webhook-id"]
    assert json.loads(again[2])["request"] == run.pending_gate.id


def test_slack_text_escapes_and_uses_fixed_fields() -> None:
    r = AuditRecord(
        3,
        "2026-12-18T09:00:00+00:00",
        "toy-0123456789ab",
        "gate.requested",
        "magister",
        {"gate": "review", "request": "toy-0123456789ab:gate:1", "note": MARKER},
        False,
        "p",
        "a" * 64,
    )
    p = build_payload(
        _Event(r, "gate.requested"),
        delivery="hd_1",
        line="toy",
        line_title="Toy & <b>x</b>",
        link_base="https://m.example.org",
    )
    assert p["line_title"] is None  # `<` is outside the title pattern
    p["line_title"] = "R&D line"
    text = slack_text(p)
    assert "R&amp;D line" in text and "`review`" in text and MARKER not in text
    assert text.endswith("<https://m.example.org/#/runs/toy-0123456789ab>")


# ----------------------------------------------------------------- boundaries
def test_a_line_cannot_declare_hooks() -> None:
    for key in ("hooks", "notify", "webhooks"):
        with pytest.raises(LineDefinitionError):
            LineDef.from_yaml(LINE + f"{key}: [x]\n")


def test_hooks_module_imports_no_model_or_budget_code() -> None:
    import magister.hooks as mod

    tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
    names = {(n.module or "") for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | {
        a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
    }
    assert not any(part in names for part in ("llm", "live", "budget", "finops"))


# ----------------------------------------------------------------- a real local receiver
class _Receiver(http.server.BaseHTTPRequestHandler):
    got: ClassVar[list[tuple[dict[str, str], bytes]]] = []

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).got.append((dict(self.headers), body))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def receiver() -> Iterator[tuple[int, type[_Receiver]]]:
    handler = type("R", (_Receiver,), {"got": []})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    yield server.server_address[1], handler
    server.shutdown()


def test_delivery_to_a_local_receiver_over_http(receiver: tuple[int, Any]) -> None:
    port, handler = receiver
    allowed = {f"127.0.0.1:{port}"}  # a port other than 80 must be listed (review N-b)
    h = WebhookHook(
        name="local",
        url=f"http://127.0.0.1:{port}/hook",
        secret=Secret(KEY_TEXT),
        events=frozenset({"gate.requested"}),
    )
    d = HookDispatcher(
        [h],
        allowed_hosts=allowed,
        allow_private_addresses=True,
        link_base="http://127.0.0.1:8000",
        sleep=lambda s: None,
    )
    eng, store = engine_with(d)
    run = run_to_gate(eng)
    d.close(timeout=10)
    [(headers, body)] = handler.got
    assert verify_signature(
        decode_key(KEY_TEXT),
        headers["webhook-id"],
        headers["webhook-timestamp"],
        body,
        headers["webhook-signature"],
        now=time.time(),
    )
    assert json.loads(body)["run_id"] == run.id
    assert headers["Host"] == f"127.0.0.1:{port}"
    [rec] = [r for r in control_records(eng, store) if r.type.startswith("hook.")]
    assert rec.type == "hook.delivered" and rec.data["outcomes"] == ["http_204"]


def test_without_private_addresses_the_local_receiver_is_refused() -> None:
    h = WebhookHook(
        name="local",
        url="http://127.0.0.1:9/hook",
        secret=Secret(KEY_TEXT),
        events=frozenset({"gate.requested"}),
    )
    with pytest.raises(HookConfigError):
        HookDispatcher([h], allowed_hosts={"127.0.0.1"})


def test_principal_ids_are_never_sent() -> None:
    t = FakeTransport()
    d = dispatcher(hook(events=("andon.pulled",)), transport=t)
    eng, _ = engine_with(d)
    run = run_to_gate(eng)
    eng.pull_andon(run, Principal.human("zz_person_zz", Role.MANAGER), reason="x")
    d.close(timeout=5)
    assert all("zz_person_zz" not in b.decode() for _, _, b in t.sent)


# ----------------------------------------------------------------- review of PR 76
@pytest.mark.parametrize(
    "url",
    ["https://hooks.example.org:80/x", "https://hooks.example.org:8443/x"],
)
def test_review_nb_https_allows_only_port_443_without_an_explicit_entry(url: str) -> None:
    with pytest.raises(HookConfigError):
        check_url(url, allowed_hosts=frozenset({"hooks.example.org"}))
    assert check_url(
        "https://hooks.example.org:443/x", allowed_hosts=frozenset({"hooks.example.org"})
    )


def test_review_nb_a_local_port_must_be_listed_even_with_private_addresses() -> None:
    with pytest.raises(HookConfigError):
        check_url(
            "http://127.0.0.1:8787/h", allowed_hosts=frozenset({"127.0.0.1"}), allow_private=True
        )
    target = check_url(
        "http://127.0.0.1:8787/h", allowed_hosts=frozenset({"127.0.0.1:8787"}), allow_private=True
    )
    assert target.port == 8787


def test_review_nc_the_deadline_covers_a_stalled_tls_handshake() -> None:
    """A server that accepts TCP and never answers the TLS ClientHello."""
    import socket

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    held: list[socket.socket] = []
    th = threading.Thread(target=lambda: held.append(listener.accept()[0]), daemon=True)
    th.start()
    t = Transport(frozenset({f"127.0.0.1:{port}"}), allow_private=True)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        t.post(f"https://127.0.0.1:{port}/x", {}, b"{}", 1)
    assert time.monotonic() - started < 3
    t.close()
    listener.close()
    for s in held:
        s.close()


def test_review_nd_a_url_that_cannot_be_parsed_is_a_refusal_not_a_crash() -> None:
    t = Transport(frozenset({"hooks.example.org"}))
    with pytest.raises(Exception) as exc:
        t.post("https://[::1/x", {}, b"{}", 1)
    assert getattr(exc.value, "outcome", "") == "refused_url"
    with pytest.raises(HookConfigError):
        check_url("https://[::1/x", allowed_hosts=frozenset({"hooks.example.org"}))
    t.close()


def test_review_nd_one_hooks_delivery_does_not_clear_anothers_mark() -> None:
    class PerHook(FakeTransport):
        def post(self, url: str, headers: Mapping[str, str], body: bytes, timeout: float) -> int:
            return 200 if "good" in url else 404

    good = WebhookHook(
        name="good",
        url="https://hooks.example.org/good",
        secret=Secret(KEY_TEXT),
        events=frozenset({"gate.requested"}),
    )
    bad = WebhookHook(
        name="bad",
        url="https://hooks.example.org/bad",
        secret=Secret(KEY_TEXT),
        events=frozenset({"gate.requested"}),
    )
    d = dispatcher(bad, good, transport=PerHook())
    eng, _ = engine_with(d)
    run = run_to_gate(eng)
    d.close(timeout=5)
    assert d.failure(run.id) == "gate.requested"  # the bad hook's mark survives
    # Rebuilt the same way from the control chain at start.
    d2 = dispatcher(bad, good, transport=PerHook())
    d2._engine = eng
    d2._rebuild_index()
    assert d2.failure(run.id) == "gate.requested"


def _receiver_module() -> Any:
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "deploy" / "hooks" / "receiver.py"
    spec = importlib.util.spec_from_file_location("hook_receiver", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_review_nd_demo_receiver_bounds_and_refuses_bad_lengths() -> None:
    mod = _receiver_module()
    assert mod.body_length(None) is None
    assert mod.body_length("-1") is None
    assert mod.body_length("abc") is None
    assert mod.body_length(str(mod.MAX_BODY + 1)) is None
    assert mod.body_length("12") == 12
    assert mod.remember("a") is True and mod.remember("a") is False
    for i in range(mod.MAX_SEEN + 5):
        mod.remember(f"id-{i}")
    assert len(mod._seen) == mod.MAX_SEEN
    key = decode_key(KEY_TEXT)
    body = b'{"event":"x"}'
    ts = int(time.time())
    assert mod.valid(key, "m1", str(ts), body, sign(key, "m1", ts, body))
    assert not mod.valid(key, "m1", str(ts - 400), body, sign(key, "m1", ts - 400, body))
