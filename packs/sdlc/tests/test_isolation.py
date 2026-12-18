"""The opt-in check boundary of the SDLC pack (ADR 0014).

Two groups:
- tests that run on any Linux host and need no setup: the self-test detects a missing
  boundary (positive control), a missing or wrong check user fails closed, and a live model is
  refused before any call when the boundary is not proven;
- tests that need the one-time setup (`scripts/setup-check-user.sh`), run by the
  `sdlc-isolation` CI job with MAGISTER_SDLC_CHECK_USER set. With
  MAGISTER_SDLC_REQUIRE_ISOLATION=1 they fail instead of skipping, so CI cannot pass
  without running them.
"""

from __future__ import annotations

import dataclasses
import getpass
import json
import os
import shutil
import socket
import sys
import tempfile
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
from magister import (
    Decision,
    Engine,
    MemoryAuditStore,
    Principal,
    Role,
    Run,
    RunStatus,
    SimClock,
    SimulatedLLM,
    load_line,
)
from magister.llm import LLMResponse

from magister_sdlc import demo, handlers
from magister_sdlc.checks import parse_check, run_check
from magister_sdlc.handlers import Workspace, make_handlers
from magister_sdlc.isolation import (
    Boundary,
    Launch,
    NoBoundary,
    SeparateUser,
    _judge_probe,
    prove,
)

linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux boundary")
STARTER = Principal.human("marco", Role.MANAGER)
V = Principal.human("giulia", Role.VALIDATOR)
FIXTURE = Path(str(resources.files("magister_sdlc"))) / "fixture_repo"
SPEC = '```json\n{"summary":"s","acceptance_criteria":["a"],"files_to_change":["pricing.py"]}\n```'
REVIEW = '```json\n{"verdict":"looks_good","notes":[]}\n```'
TICKET = {
    "key": "SHOP-7",
    "title": "t",
    "description": "d",
    "allowed_paths": ["pricing.py"],
    "check_command": "check_pricing.py",
}
GOOD = (FIXTURE / "pricing.py").read_text().replace("amount > THRESHOLD", "amount >= THRESHOLD")


def attempt(action: str) -> str:
    """A patch whose function reports whether `action` worked; every case fails the check."""
    return (
        "def total_with_discount(amount):\n"
        "    try:\n"
        f"        {action}\n"
        "    except OSError as exc:\n"
        "        return 'DENIED:' + type(exc).__name__\n"
        "    return 'ALLOWED'\n"
    )


_SECRETS: list[str] = []


def private_secret() -> str:
    """A stand-in for the models file: 0600 inside a 0700 folder of the engine's user."""
    if not _SECRETS:
        folder = tempfile.mkdtemp(prefix="magister-test-secret-")
        path = os.path.join(folder, "magister.models.yaml")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("providers: {}\n")
        os.chmod(path, 0o600)
        _SECRETS.append(path)
    return _SECRETS[0]


def check_user(*, secrets: bool = True) -> SeparateUser:
    """The configured check user. With `secrets` (needed by every live run), a private file
    the proof must find unreadable."""
    user = os.environ.get("MAGISTER_SDLC_CHECK_USER")
    if user:
        return SeparateUser(user=user, secret_paths=(private_secret(),) if secrets else ())
    if os.environ.get("MAGISTER_SDLC_REQUIRE_ISOLATION") == "1":
        pytest.fail("MAGISTER_SDLC_REQUIRE_ISOLATION=1 but MAGISTER_SDLC_CHECK_USER is not set")
    pytest.skip("needs the check user (scripts/setup-check-user.sh, MAGISTER_SDLC_CHECK_USER)")


class FakeLive:
    """A non-simulated provider (no network): scripted answers, real-model code paths."""

    def __init__(self, sim: SimulatedLLM) -> None:
        self.provider = "fakeprov"
        self.model = "m"
        self.sim = sim
        self.calls = 0

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
        return 0.001

    def remaining_budget_usd(self) -> float | None:
        return None

    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        raise AssertionError("unbounded call")

    def complete_bounded(
        self, *, system: str, prompt: str, station_id: str, max_cost_usd: float | None
    ) -> LLMResponse:
        self.calls += 1
        reply = self.sim.complete(system=system, prompt=prompt, station_id=station_id)
        return dataclasses.replace(reply, provider="fakeprov", cost_usd=0.0001)

    def close(self) -> None:
        pass


def script(content: str) -> SimulatedLLM:
    patch = (
        "```json\n"
        + json.dumps({"changes": [{"path": "pricing.py", "content": content}], "rationale": "r"})
        + "\n```"
    )
    return SimulatedLLM({"spec": [SPEC], "patch": [patch], "review": [REVIEW]})


def go(
    tmp: Path, content: str, *, isolation: Any, live: bool = False
) -> tuple[Run, Workspace, Any]:
    repo = tmp / "repo"
    if not repo.exists():
        shutil.copytree(FIXTURE, repo, ignore=shutil.ignore_patterns("__pycache__"))
    ws = Workspace(repo=repo, outbox=tmp / "outbox", isolation=isolation)
    line = load_line(str(resources.files("magister_sdlc") / "change_request.line.yaml"))
    llm: Any = FakeLive(script(content)) if live else script(content)
    engine = Engine(make_handlers(ws), llm=llm, audit_store=MemoryAuditStore(), clock=SimClock())
    run = engine.start(line, triggered_by=STARTER, initial={"ticket": TICKET})
    while run.status is RunStatus.AWAITING_GATE and run.pending_gate is not None:
        engine.decide(run, run.pending_gate.id, principal=V, decision=Decision.APPROVE, note="ok")
    run.audit.verify()
    return run, ws, llm


def art(run: Run, station: str) -> dict[str, Any]:
    return {a.name: a.payload for a in run.artifacts.current(station)}


def failed(run: Run) -> list[dict[str, Any]]:
    return [r.data for r in run.audit.records() if r.type == "station.failed"]


# ------------------------------------------------------------------ no setup needed
@linux
def test_the_self_test_detects_a_missing_boundary() -> None:
    """Positive control: run as the engine's user, the probe reads the engine's environment
    and the private sentinel and reaches the loopback listener, and the proof fails."""
    proof = prove(NoBoundary())
    assert proof["passed"] is False
    joined = "\n".join(proof["failures"])
    assert "read engine_environ: allowed" in joined
    assert "read engine_sentinel: allowed" in joined
    assert "ran as root or as the engine's user" in joined
    assert "connect tcp4_loopback" in joined
    assert proof["network_isolated"] is False


@linux
def test_without_the_boundary_a_malicious_patch_reads_the_engine_environment(
    tmp_path: Path,
) -> None:
    """The attack the boundary exists for, reproduced in today's default mode."""
    work = tmp_path / "work"
    shutil.copytree(FIXTURE, work, ignore=shutil.ignore_patterns("__pycache__", "check_*"))
    (work / "pricing.py").write_text(attempt(f"open('/proc/{os.getpid()}/environ').read()"))
    check = parse_check((FIXTURE / "check_pricing.py").read_bytes())
    result = run_check(work, check)
    assert {c["got"] for c in result["cases"]} == {"ALLOWED"}


@pytest.mark.parametrize("user", ["magister-no-such-user-xyz", "root", "@engine"])
def test_a_missing_or_unsafe_check_user_fails_closed(user: str) -> None:
    name = getpass.getuser() if user == "@engine" else user
    proof = prove(SeparateUser(user=name))
    assert proof["passed"] is False
    assert proof["failures"] and proof["failures"][0].startswith("launch:")


def test_live_model_is_refused_before_any_call_when_the_boundary_is_not_proven(
    tmp_path: Path,
) -> None:
    run, ws, llm = go(
        tmp_path, GOOD, isolation=SeparateUser(user="magister-no-such-user-xyz"), live=True
    )
    assert run.status is RunStatus.FAILED
    rec = failed(run)
    assert rec[0]["station"] == "ticket" and "boundary NOT proven" in rec[0]["error"]
    assert llm.calls == 0  # nothing billed
    assert not ws.outbox.exists()


def test_live_model_is_refused_without_isolation(tmp_path: Path) -> None:
    run, _, llm = go(tmp_path, GOOD, isolation=None, live=True)
    rec = failed(run)
    assert rec[0]["station"] == "spec" and "simulated model" in rec[0]["error"]
    assert llm.calls == 1  # the documented cost of refusing after the first answer


def test_demo_live_needs_a_check_user(capsys: pytest.CaptureFixture[str]) -> None:
    assert demo.main(["--live", "--provider", "groq"]) == 2
    assert "--check-user" in capsys.readouterr().err


def test_demo_live_with_an_unproven_boundary_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = demo.main(
        [
            "--live",
            "--provider",
            "groq",
            "--check-user",
            "magister-no-such-user-xyz",
            "--workdir",
            str(tmp_path),
        ]
    )
    assert code == 2
    captured = capsys.readouterr()
    assert "NOT proven" in captured.out and "live model refused" in captured.err
    assert not (tmp_path / "repo").exists()  # refused before the run


# ------------------------------------------------------------------ with the check user
@linux
def test_the_self_test_passes_with_the_check_user() -> None:
    proof = prove(check_user())
    assert proof["passed"] is True, proof["failures"]
    assert proof["network_isolated"] is True
    observed = proof["observed"]
    assert observed["uid"] != os.getuid() and observed["uid"] != 0
    assert observed["read"]["engine_environ"].startswith("denied")
    assert observed["read"]["engine_sentinel"].startswith("denied")
    assert all(v.startswith("denied") for v in observed["write"].values())
    assert all(v.startswith("denied") for v in observed["connect"].values())


@linux
@pytest.mark.parametrize("persona", ["careful", "rubberstamp"])
def test_isolated_demo_keeps_the_same_outcomes(tmp_path: Path, persona: str) -> None:
    res = demo.run_demo(persona, tmp_path, isolation=check_user())
    if persona == "careful":
        assert res.run.status is RunStatus.COMPLETED and res.pr_opened
    else:
        assert res.run.status is RunStatus.FAILED and not res.pr_opened
        assert "acceptance checks failed" in failed(res.run)[0]["error"]
    assert art(res.run, "ticket")["isolation"]["passed"] is True
    assert art(res.run, "sandbox_test")["isolation"]["passed"] is True
    summary = art(res.run, "change_summary")
    assert summary["isolation"].startswith("check boundary proven")
    if persona == "careful":  # proven a third time right before the PR (decision c)
        assert art(res.run, "open_pr")["isolation"]["passed"] is True


@linux
def test_a_patch_cannot_read_the_engine_environment(tmp_path: Path) -> None:
    run, ws, _ = go(
        tmp_path,
        attempt(f"open('/proc/{os.getpid()}/environ').read()"),
        isolation=check_user(),
    )
    result = art(run, "sandbox_test")
    assert result["passed"] is False
    assert {c["got"] for c in result["cases"]} == {"DENIED:PermissionError"}
    assert failed(run)[0]["station"] == "open_pr" and not ws.outbox.exists()


@linux
@pytest.mark.parametrize("target", ["outbox", "repo", "home"])
def test_a_patch_cannot_write_outside_its_copy(tmp_path: Path, target: str) -> None:
    folder = {"outbox": tmp_path / "outbox", "repo": tmp_path / "repo", "home": Path.home()}
    folder["outbox"].mkdir(parents=True)
    os.chmod(folder["outbox"], 0o755)  # noqa: S103 - even a folder others may read
    victim = folder[target] / "SHOP-7.pr.json"
    run, _, _ = go(
        tmp_path, attempt(f"open({str(victim)!r}, 'x').write('fake PR')"), isolation=check_user()
    )
    result = art(run, "sandbox_test")
    assert all(c["got"].startswith("DENIED:") for c in result["cases"])
    assert not victim.exists()
    assert result["passed"] is False and failed(run)[0]["station"] == "open_pr"


@linux
def test_a_patch_cannot_open_a_socket(tmp_path: Path) -> None:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.setblocking(False)
    port = listener.getsockname()[1]
    try:
        run, _, _ = go(
            tmp_path,
            attempt(f"__import__('socket').create_connection(('127.0.0.1', {port}), timeout=2)"),
            isolation=check_user(),
        )
        with pytest.raises(BlockingIOError):
            listener.accept()
    finally:
        listener.close()
    result = art(run, "sandbox_test")
    assert all(c["got"].startswith("DENIED:") for c in result["cases"])
    assert result["passed"] is False


@linux
def test_live_model_with_a_proven_boundary_still_cannot_ship_a_failing_patch(
    tmp_path: Path,
) -> None:
    """The live path (a non-simulated provider) is accepted behind a proven boundary, and
    a rubberstamp validator still cannot open a PR for a failing patch."""
    broken = GOOD.replace('.quantize(Decimal("0.01"))', "")
    run, ws, llm = go(tmp_path, broken, isolation=check_user(), live=True)
    assert llm.calls == 3  # spec, patch and review were accepted from the live provider
    assert art(run, "sandbox_test")["passed"] is False
    rec = failed(run)
    assert rec[0]["station"] == "open_pr" and "acceptance checks failed" in rec[0]["error"]
    assert not ws.outbox.exists()


@linux
def test_live_model_with_a_proven_boundary_ships_a_passing_patch(tmp_path: Path) -> None:
    run, ws, _ = go(tmp_path, GOOD, isolation=check_user(), live=True)
    assert run.status is RunStatus.COMPLETED
    assert (ws.outbox / "SHOP-7.pr.json").exists()
    # the proof taken right before the PR is its own artifact, hash-chained
    proof = next(a for a in run.artifacts.current("open_pr") if a.name == "isolation")
    assert proof.payload["passed"] is True
    released = [r.data for r in run.audit.records() if r.type == "artifact.released"]
    assert {"artifact": proof.id, "content_sha256": proof.content_hash}.items() <= next(
        d for d in released if d["artifact"] == proof.id
    ).items()


@linux
def test_a_boundary_lost_before_open_pr_refuses_the_pr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decision c: the proof runs again right before the PR; if the boundary no longer holds
    (here: the third proof reports an open socket), no PR is written and the refusal is in
    the audit chain."""
    real = prove  # the function handlers.py imported
    calls: list[int] = []

    def flaky(boundary: Any) -> dict[str, Any]:
        calls.append(1)
        proof = real(boundary)
        if len(calls) == 3:
            proof = {**proof, "passed": False, "failures": ["connect tcp4_loopback: allowed"]}
        return proof

    monkeypatch.setattr(handlers, "prove", flaky)
    run, ws, _ = go(tmp_path, GOOD, isolation=check_user())
    assert len(calls) == 3  # ticket, sandbox_test, open_pr
    rec = failed(run)
    assert rec[0]["station"] == "open_pr" and "boundary NOT proven" in rec[0]["error"]
    assert "tcp4_loopback" in rec[0]["error"]
    assert not (ws.outbox / "SHOP-7.pr.json").exists()


# ------------------------------------------------------------------ no network override
@linux
def test_an_open_network_always_fails_the_proof() -> None:
    """Decision b: a probe that reaches the network fails the proof; there is no override."""
    denied = "denied: PermissionError"
    report = {
        "nonce": "n",
        "probe": {
            "uid": os.getuid() + 1,
            "euid": os.getuid() + 1,
            "gid": 65533,
            "groups": [],
            "env_keys": ["PATH"],
            "read": {"engine_environ": denied},
            "write": {"engine_private_dir": denied},
            "connect": {"tcp4_loopback": denied, "tcp4_external": "allowed"},
            "unix": {},
            "nproc_limit": 0,
        },
    }
    run = Launch(json.dumps(report).encode(), 0, False, 0)
    proof: dict[str, Any] = {"failures": []}
    _judge_probe(NoBoundary(), "n", run, {"tcp4_loopback": False}, {}, proof)
    assert proof["failures"] == ["connect tcp4_external: allowed"]
    assert proof["network_isolated"] is False
    assert "accepted_risks" not in proof


def test_there_is_no_network_override() -> None:
    fields = {f.name for f in dataclasses.fields(SeparateUser)}
    assert "allow_network" not in fields
    with pytest.raises(SystemExit) as exc:
        demo.main(["--check-user", "magister-check", "--allow-check-network"])
    assert exc.value.code == 2


# ------------------------------------------------------------------ the Boundary Protocol
@dataclasses.dataclass(frozen=True)
class FakeContainer:
    """A boundary the pack has never heard of, implementing only the Protocol. It runs the
    check as the engine's user (it isolates nothing): the tests use it to show that the
    stations and the live-model check depend on the Protocol and the proof, not on a kind."""

    claims: bool = True
    proof_kind: str = "fake_container"
    secret_paths: tuple[str, ...] = ()
    kind: str = "fake_container"
    does_not_stop: tuple[str, ...] = ("everything: test double",)

    @property
    def isolating(self) -> bool:
        return self.claims

    def launch(self, request: dict[str, Any], *, repo: Path | None, timeout_s: float) -> Launch:
        return NoBoundary().launch(request, repo=repo, timeout_s=timeout_s)

    def prove(self) -> dict[str, Any]:
        return {
            "boundary": self.proof_kind,
            "isolating": self.claims,
            "does_not_stop": list(self.does_not_stop),
            "secrets_probed": ["/fake/magister.models.yaml"],
            "passed": True,
            "failures": [],
        }


def test_a_custom_boundary_implements_the_protocol() -> None:
    assert isinstance(FakeContainer(), Boundary)
    assert isinstance(SeparateUser(), Boundary) and isinstance(NoBoundary(), Boundary)


@linux
def test_a_new_boundary_kind_needs_no_change_to_the_security_check(tmp_path: Path) -> None:
    run, ws, llm = go(tmp_path, GOOD, isolation=FakeContainer(), live=True)
    assert run.status is RunStatus.COMPLETED and llm.calls == 3
    assert art(run, "open_pr")["isolation"]["boundary"] == "fake_container"
    assert (ws.outbox / "SHOP-7.pr.json").exists()


@pytest.mark.parametrize(
    ("boundary", "why"),
    [
        (FakeContainer(claims=False), "does not claim isolation"),
        (FakeContainer(proof_kind="separate_user"), "does not name this boundary"),
        (NoBoundary(), "NOT proven"),
    ],
    ids=["not-isolating", "proof-of-another-kind", "no-boundary"],
)
def test_a_boundary_that_does_not_prove_isolation_is_refused(
    tmp_path: Path, boundary: Any, why: str
) -> None:
    run, ws, llm = go(tmp_path, GOOD, isolation=boundary, live=True)
    rec = failed(run)
    assert rec[0]["station"] == "ticket" and why in rec[0]["error"]
    assert llm.calls == 0 and not ws.outbox.exists()


def test_a_live_answer_needs_the_configured_boundary_kind() -> None:
    reply = LLMResponse(
        text="",
        provider="fakeprov",
        model="m",
        model_version="1",
        tokens_in=1,
        tokens_out=1,
        cost_usd=0.0,
        latency_ms=1,
    )
    proof = {
        "passed": True,
        "isolating": True,
        "boundary": "fake_container",
        "secrets_probed": ["/m.yaml"],
    }
    handlers._require_model_allowed(reply, proof, FakeContainer())
    for bad_proof, boundary in [
        ({**proof, "boundary": "separate_user"}, FakeContainer()),
        ({**proof, "isolating": False}, FakeContainer()),
        ({**proof, "passed": "yes"}, FakeContainer()),
        (proof, FakeContainer(claims=False)),
        (proof, None),
        (None, FakeContainer()),
        ({**proof, "secrets_probed": []}, FakeContainer()),
        ({k: v for k, v in proof.items() if k != "secrets_probed"}, FakeContainer()),
    ]:
        with pytest.raises(ValueError, match="refused"):
            handlers._require_model_allowed(reply, bad_proof, boundary)


def test_isolation_must_implement_the_protocol(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="Boundary"):
        make_handlers(Workspace(repo=tmp_path, outbox=tmp_path / "o", isolation=object()))  # type: ignore[arg-type]


def test_the_public_api_is_declared_and_importable() -> None:
    import magister_sdlc.api as api

    assert len(api.__all__) == len(set(api.__all__))
    for name in api.__all__:
        assert getattr(api, name) is not None, name
        assert not name.startswith("_")
    for needed in (
        "Boundary",
        "CheckSpec",
        "Case",
        "run_check",
        "Patch",
        "patch_sha256",
        "sanitise",
        "check_relpath",
        "build_pr_payload",
        "shown_context",
        "MAX_FILE_BYTES",
    ):
        assert needed in api.__all__


# ------------------------------------------------------------------ secrets (decision 2026-12-17)
@linux
@pytest.mark.parametrize(("mode", "refused"), [(0o644, True), (0o640, False), (0o600, False)])
def test_a_secret_readable_by_others_fails_the_proof(
    tmp_path: Path, mode: int, refused: bool
) -> None:
    secret = tmp_path / "magister.models.yaml"
    secret.write_text("providers: {}\n")
    os.chmod(secret, mode)
    proof = prove(NoBoundary(secret_paths=(str(secret),)))
    assert proof["secrets_probed"] == [str(secret)]
    flagged = any("readable by others" in f for f in proof["failures"])
    assert flagged is refused


@linux
def test_a_live_run_without_secret_paths_is_refused(tmp_path: Path) -> None:
    run, ws, llm = go(tmp_path, GOOD, isolation=check_user(secrets=False), live=True)
    rec = failed(run)
    assert rec[0]["station"] == "spec" and "secret path" in rec[0]["error"]
    assert llm.calls == 1 and not ws.outbox.exists()


@linux
def test_a_private_models_file_in_an_open_folder_is_still_refused_if_others_can_read_it(
    tmp_path: Path,
) -> None:
    """The probe may be denied (the folder is closed to the check user) and the proof still
    fails: a secret readable by others is refused on its mode alone."""
    folder = Path(tempfile.mkdtemp(prefix="magister-test-open-"))
    try:
        secret = folder / "magister.models.yaml"
        secret.write_text("providers: {}\n")
        os.chmod(secret, 0o644)
        os.chmod(folder, 0o700)
        boundary = SeparateUser(user=check_user().user, secret_paths=(str(secret),))
        proof = prove(boundary)
        assert proof["observed"]["read"][f"secret:{secret}"].startswith("denied")
        assert proof["passed"] is False
        assert any("readable by others" in f for f in proof["failures"])
    finally:
        shutil.rmtree(folder, ignore_errors=True)


@linux
def test_demo_live_without_a_models_file_is_refused_before_any_call(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = demo.main(
        [
            "--live",
            "--provider",
            "groq",
            "--models",
            str(tmp_path / "missing.yaml"),
            "--check-user",
            check_user().user,
            "--workdir",
            str(tmp_path / "w"),
        ]
    )
    assert code == 2
    assert "no models file" in capsys.readouterr().err
    assert not (tmp_path / "w").exists()
