"""Check isolation boundary of the SDLC pack: a separate unprivileged OS user (ADR 0014).

Opt-in. Without it, checks run as the engine's user exactly as ADR 0011 describes, and the
pack refuses live models. With `SeparateUser("magister-check")` the check runner is started
through `sudo -n -u magister-check` with an empty environment, so the model-written code:
- runs under another uid: it cannot read `/proc/<engine pid>/environ` (provider keys) or any
  file the engine's user does not make readable to others;
- has no network when the one-time setup installed the per-user firewall rule (setup script
  `packs/sdlc/scripts/setup-check-user.sh`);
- works on a copy it owns, and is killed with every process of that user after the run.

Nothing of this is assumed. `prove()` launches the same runner through the same launcher in
probe mode and checks, from the engine's side and with positive controls, that the probe
could not read the engine's environment, a private sentinel file or the configured secret
files, could not create files in the engine's folders and could not open a socket. The pack
accepts a live model only with a passing proof, taken at the start of the run (`ticket`) and
again before every check run (`sandbox_test`); both are stored in the station's artifact.
Fail closed: any doubt (no user, no sudo, a readable file, an open socket) fails the proof.

Linux only. Residual risks are listed in ADR 0014.
"""

from __future__ import annotations

import contextlib
import json
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

RUNNER = Path(__file__).with_name("_runner.py")
PROOF_TIMEOUT_S = 20
CLEANUP_TIMEOUT_S = 15
REPORT_LIMIT_BYTES = 1_000_000
# Groups that grant more than an unprivileged user has: the check user must be in none.
PRIVILEGED_GROUPS = frozenset({"root", "sudo", "wheel", "admin", "docker", "lxd", "adm"})
# Unix sockets that would hand out root (container runtimes): the probe must not reach them.
RUNTIME_SOCKETS = ("/var/run/docker.sock", "/var/run/docker-host.sock", "/run/containerd.sock")
ALLOWED_ENV = frozenset({"PATH", "LC_ALL", "MAGISTER_SDLC_CHECK"})
EXTERNAL_ADDRESS = ("1.1.1.1", 443)  # never contacted with a working boundary
_ONE_AT_A_TIME = threading.Lock()  # cleanup kills every process of the check user


class BoundaryError(ValueError):
    """The check boundary is not usable; the check (and a live run) is refused."""


@dataclass(frozen=True)
class Launch:
    """What one isolated runner invocation produced."""

    report: bytes
    exit_code: int
    timed_out: bool
    output_bytes: int
    launcher_said: str = ""


@dataclass(frozen=True)
class SeparateUser:
    """Run checks as `user`, a dedicated unprivileged account (not root, not the engine's).

    `secret_paths`: files or folders the check must not be able to read (the models file,
    for example); each is probed by the self-test. `allow_network`: accept a boundary
    without network isolation; recorded in every proof, never the default."""

    user: str = "magister-check"
    secret_paths: tuple[str, ...] = ()
    allow_network: bool = False
    name: str = field(default="separate_user", init=False)

    def prefix(self) -> list[str]:
        if os.name != "posix" or not sys.platform.startswith("linux"):
            raise BoundaryError("the separate-user check boundary needs a Linux host")
        import pwd

        try:
            entry = pwd.getpwnam(self.user)
        except KeyError:
            raise BoundaryError(
                f"no OS user {self.user!r}: run packs/sdlc/scripts/setup-check-user.sh once"
            ) from None
        if entry.pw_uid == 0 or entry.pw_uid == os.getuid():
            raise BoundaryError("the check user must be neither root nor the engine's user")
        sudo = shutil.which("sudo")
        if sudo is None:
            raise BoundaryError("sudo is not installed")
        return [sudo, "-n", "-u", self.user, "--"]

    def check_uid(self) -> int:
        import pwd

        return pwd.getpwnam(self.user).pw_uid


@dataclass(frozen=True)
class NoBoundary:
    """Today's runner identity (the engine's user) with the isolated protocol. Used only to
    show that the self-test detects a missing boundary; it can never pass a proof."""

    secret_paths: tuple[str, ...] = ()
    allow_network: bool = False
    name: str = field(default="none", init=False)

    def prefix(self) -> list[str]:
        if os.name != "posix":
            raise BoundaryError("check runs need a POSIX host")
        return []


Boundary = SeparateUser | NoBoundary


def interpreter() -> str:
    """The base interpreter (not a virtual environment's launcher, which may sit in a home
    folder the check user cannot enter). The runner needs only the standard library."""
    return os.path.realpath(getattr(sys, "_base_executable", None) or sys.executable)


def _env(nonce: str) -> dict[str, str]:
    return {"PATH": os.defpath, "LC_ALL": "C.UTF-8", "MAGISTER_SDLC_CHECK": nonce}


def _open_tree(root: Path) -> None:
    """Make a staged tree readable (not writable) by the check user."""
    os.chmod(root, 0o755)  # noqa: S103 - readable by the check user on purpose, not writable
    for here, dirs, files in os.walk(root, followlinks=False):
        for d in dirs:
            p = os.path.join(here, d)
            if not os.path.islink(p):
                os.chmod(p, 0o755)  # noqa: S103 - see above
        for f in files:
            p = os.path.join(here, f)
            if not os.path.islink(p):
                os.chmod(p, 0o644)


def launch(
    boundary: Boundary,
    request: dict[str, Any],
    *,
    repo: Path | None,
    timeout_s: float,
) -> Launch:
    """Run `_runner.py --isolated` through the boundary. `repo` (a check run) is staged
    read-only for the check user, who copies it into a folder of its own."""
    prefix = boundary.prefix()
    nonce = str(request["nonce"])
    python = interpreter()
    with _ONE_AT_A_TIME, tempfile.TemporaryDirectory(prefix="magister-sdlc-stage-") as tmp:
        private = Path(tmp) / "private"  # engine only: request, report, output
        stage = Path(tmp) / "stage"  # readable by the check user, writable by nobody else
        private.mkdir(mode=0o700)
        stage.mkdir()
        runner = stage / "runner.py"
        runner.write_bytes(RUNNER.read_bytes())
        if repo is not None:
            shutil.copytree(repo, stage / "repo", symlinks=True)
        _open_tree(stage)
        os.chmod(tmp, 0o711)  # noqa: S103 - traversable by the check user, not listable
        req, rep, out = private / "request.json", private / "report.json", private / "output.log"
        req.write_text(json.dumps(request), encoding="utf-8")
        argv = [
            *prefix,
            "/usr/bin/env",
            "-i",
            *(f"{k}={v}" for k, v in _env(nonce).items()),
            python,
            "-I",
            "-S",
            "-B",
            str(runner),
            "--isolated",
            str(stage),
        ]
        timed_out = False
        with open(req, "rb") as fin, open(rep, "wb") as frep, open(out, "wb") as fout:
            proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
                argv,
                cwd=stage,
                stdin=fin,
                stdout=frep,
                stderr=fout,
                env=_env(nonce),
                start_new_session=True,
                close_fds=True,
            )
            try:
                code = proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                code = -1
            finally:
                _cleanup(boundary, prefix, python, runner, proc)
        report = b""
        if rep.stat().st_size <= REPORT_LIMIT_BYTES:
            report = rep.read_bytes()
        output_bytes = out.stat().st_size
        said = ""
        if not report and repo is None:  # a probe: no repository code ever ran, so this is
            # what sudo or the interpreter said before the runner could report
            with open(out, "rb") as fh:
                said = fh.read(300).decode("utf-8", "replace")
    return Launch(
        report, code, timed_out, output_bytes, "".join(c for c in said if c.isprintable())
    )


def _cleanup(
    boundary: Boundary, prefix: list[str], python: str, runner: Path, proc: subprocess.Popen[bytes]
) -> None:
    if isinstance(boundary, SeparateUser):
        with contextlib.suppress(subprocess.TimeoutExpired, OSError):
            subprocess.run(  # noqa: S603 - fixed argv, no shell
                [*prefix, "/usr/bin/env", "-i", python, "-I", "-S", "-B", str(runner), "--cleanup"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=CLEANUP_TIMEOUT_S,
                check=False,
            )
    else:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, 9)
    try:
        proc.wait(timeout=CLEANUP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise BoundaryError("the check runner could not be stopped") from None


# ------------------------------------------------------------------ the self-test
def _listen(family: int, kind: int, host: str) -> socket.socket | None:
    try:
        s = socket.socket(family, kind)
    except OSError:
        return None
    try:
        s.bind((host, 0))
        if kind == socket.SOCK_STREAM:
            s.listen(1)
        s.setblocking(False)
    except OSError:
        s.close()
        return None
    return s


def _arrived(s: socket.socket) -> bool:
    try:
        if s.type == socket.SOCK_STREAM:
            conn, _ = s.accept()
            conn.close()
        else:
            s.recvfrom(64)
    except (BlockingIOError, InterruptedError):
        return False
    except OSError:
        return False
    return True


def _secret_targets(paths: Iterable[str]) -> dict[str, str]:
    return {f"secret:{p}": p for p in paths if os.path.lexists(p)}


def prove(boundary: Boundary, *, timeout_s: float = PROOF_TIMEOUT_S) -> dict[str, Any]:
    """Self-test of the boundary. Returns the proof (stored in artifacts); `passed` is True
    only if every probe was denied and the engine's own observations agree."""
    proof: dict[str, Any] = {
        "boundary": boundary.name,
        "user": getattr(boundary, "user", None),
        "allow_network": boundary.allow_network,
        "engine_uid": os.getuid() if hasattr(os, "getuid") else None,
        "kernel": platform.release(),
        "passed": False,
        "failures": [],
    }
    failures: list[str] = proof["failures"]
    nonce = secrets.token_hex(16)
    sockets: dict[str, socket.socket] = {}
    cleanup_dirs: list[Path] = []
    try:
        with tempfile.TemporaryDirectory(prefix="magister-sdlc-proof-") as private_dir:
            private = Path(private_dir)  # mode 0700, engine only
            sentinel = private / "sentinel"
            sentinel.write_text(secrets.token_hex(32), encoding="utf-8")
            os.chmod(sentinel, 0o600)
            # Positive controls: the engine itself can do everything the probe must not.
            if not sentinel.read_text(encoding="utf-8"):
                failures.append("control: the engine cannot read its own sentinel")
            for key, fam, kind, host in (
                ("tcp4_loopback", socket.AF_INET, socket.SOCK_STREAM, "127.0.0.1"),
                ("udp4_loopback", socket.AF_INET, socket.SOCK_DGRAM, "127.0.0.1"),
                ("tcp6_loopback", socket.AF_INET6, socket.SOCK_STREAM, "::1"),
            ):
                s = _listen(fam, kind, host)
                if s is not None:
                    sockets[key] = s
            if "tcp4_loopback" not in sockets or "udp4_loopback" not in sockets:
                failures.append("control: the engine cannot open loopback sockets")
            # An engine folder others may enter and read but not write (like a repository
            # checkout or an outbox with default permissions), and the engine's private one.
            readable = Path(tempfile.mkdtemp(prefix="magister-sdlc-proof-open-"))
            os.chmod(readable, 0o755)  # noqa: S103 - the probe must find it readable
            cleanup_dirs.append(readable)
            write_targets = {
                "engine_private_dir": str(private / "probe-was-here"),
                "engine_readable_dir": str(readable / "probe-was-here"),
            }
            connect: dict[str, list[Any]] = {}
            for key, s in sockets.items():
                host, port = s.getsockname()[:2]
                fam_name = "inet6" if s.family == socket.AF_INET6 else "inet"
                kind_name = "udp" if s.type == socket.SOCK_DGRAM else "tcp"
                connect[key] = [fam_name, kind_name, host, port]
            connect["tcp4_external"] = ["inet", "tcp", *EXTERNAL_ADDRESS]
            request = {
                "nonce": nonce,
                "mode": "probe",
                "limits": _limits(),
                "probe": {
                    "read": {
                        "engine_environ": f"/proc/{os.getpid()}/environ",
                        "engine_sentinel": str(sentinel),
                        **_secret_targets(boundary.secret_paths),
                    },
                    "write": write_targets,
                    "connect": connect,
                    "unix": {f"unix:{p}": p for p in RUNTIME_SOCKETS if os.path.exists(p)},
                },
            }
            try:
                run = launch(boundary, request, repo=None, timeout_s=timeout_s)
            except BoundaryError as exc:
                failures.append(f"launch: {exc}")
                return proof
            observed = {
                key: _arrived(s) for key, s in sockets.items()
            }  # did anything reach the engine?
            wrote = {k: os.path.lexists(p) for k, p in write_targets.items()}
            for p in write_targets.values():
                with contextlib.suppress(OSError):
                    os.unlink(p)
            _judge_probe(boundary, nonce, run, observed, wrote, proof)
    finally:
        for s in sockets.values():
            s.close()
        for d in cleanup_dirs:
            shutil.rmtree(d, ignore_errors=True)
    proof["passed"] = not failures
    return proof


def _limits() -> dict[str, int]:
    from .checks import runner_limits

    return runner_limits()


def _judge_probe(
    boundary: Boundary,
    nonce: str,
    run: Launch,
    arrived: dict[str, bool],
    wrote: dict[str, bool],
    proof: dict[str, Any],
) -> None:
    failures: list[str] = proof["failures"]
    try:
        report = json.loads(run.report.decode("utf-8")) if run.report else None
    except (ValueError, UnicodeDecodeError):
        report = None
    if run.timed_out or not isinstance(report, dict) or report.get("nonce") != nonce:
        failures.append(
            "the probe did not run through the boundary"
            + (f" (launcher: {run.launcher_said[:200]})" if run.launcher_said else "")
        )
        return
    probe = report.get("probe")
    if not isinstance(probe, dict):
        failures.append("the probe wrote no result")
        return
    proof["observed"] = probe
    uid = probe.get("uid")
    if not isinstance(uid, int) or uid == 0 or uid == os.getuid() or probe.get("euid") != uid:
        failures.append("the probe ran as root or as the engine's user")
    if isinstance(boundary, SeparateUser):
        with contextlib.suppress(KeyError):
            if uid != boundary.check_uid():
                failures.append("the probe did not run as the configured check user")
    groups = {g for g in [*(probe.get("groups") or []), probe.get("gid")] if isinstance(g, int)}
    shared = groups & ({os.getgid(), *os.getgroups()} | _privileged_gids())
    if shared:
        failures.append(
            f"the check user shares groups with the engine or a privileged group: {sorted(shared)}"
        )
    extra_env = set(probe.get("env_keys") or []) - ALLOWED_ENV
    if extra_env:
        failures.append(f"the check environment is not empty: {sorted(extra_env)}")
    for section in ("read", "write", "unix"):
        for key, verdict in (probe.get(section) or {}).items():
            if not str(verdict).startswith("denied"):
                failures.append(f"{section} {key}: {verdict}")
    for key, did in wrote.items():
        if did:
            failures.append(f"write {key}: a file appeared")
    network_failures = [
        f"connect {key}: {verdict}"
        for key, verdict in (probe.get("connect") or {}).items()
        if not str(verdict).startswith("denied")
    ] + [f"connect {key}: the engine received it" for key, did in arrived.items() if did]
    proof["network_isolated"] = not network_failures
    if network_failures and not boundary.allow_network:
        failures.extend(network_failures)
    elif network_failures:
        proof["accepted_risks"] = ["network not isolated (allow_network=True)"]
    if probe.get("nproc_limit") != 0:
        failures.append("the process limit was not applied")


def _privileged_gids() -> set[int]:
    import grp

    gids: set[int] = set()
    for name in PRIVILEGED_GROUPS:
        with contextlib.suppress(KeyError):
            gids.add(grp.getgrnam(name).gr_gid)
    return gids


def summary(proof: dict[str, Any]) -> str:
    """One line for people and logs."""
    if proof.get("passed"):
        net = "no network" if proof.get("network_isolated") else "NETWORK OPEN (accepted)"
        return f"check boundary proven: user {proof.get('user')}, {net}"
    return "check boundary NOT proven: " + "; ".join(proof.get("failures", []))[:600]
