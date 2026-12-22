"""The Control Room FastAPI application (ADR 0006).

Authentication happens here; authorisation never does: every action calls the engine with
the authenticated principal, and the engine refuses (and records) what the role cannot do.
"""

from __future__ import annotations

import contextlib
import importlib
import logging
import os
import sqlite3
import tempfile
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from starlette.concurrency import run_in_threadpool

from .. import __version__
from ..audit import AuditStore, SqliteAuditStore
from ..budget import default_budget_usd, worst_case
from ..connectors.config import (
    ConnectorSetupError,
    OpenConnectors,
    check_lines,
    open_connectors,
)
from ..documents import InputRefused
from ..engine import TERMINAL
from ..errors import (
    ArtifactIntegrityError,
    AuditIntegrityError,
    LineStopped,
    MagisterError,
    PermissionDenied,
)
from ..hooks import (
    LINE_KEY_RE,
    HookConfigError,
    HookDispatcher,
    hooks_from_config,
    observe,
)
from ..hosting import LineSpec, discover_lines
from ..principals import Permission, Principal, PrincipalKind
from ..secrets import SecretsError, SecretsProvider, build_secrets_provider
from ..state import RunStateStore, SqliteRunStateStore, StateSchemaError
from .auth import FailureLimiter, Session, SessionStore
from .config import (
    ConfigError,
    ServerConfig,
    constant_time_equals,
    load_audit_key,
)
from .identity import (
    Credentials,
    IdentityConfigError,
    IdentityProvider,
    TokenDigestIdentity,
    build_identity,
)
from .middleware import SAFE_METHODS, SecurityMiddleware, TelemetryMiddleware
from .models import (
    AndonIn,
    AndonStateOut,
    DecisionIn,
    ErrorOut,
    GateDetail,
    GateQueueItem,
    HealthOut,
    LineOut,
    LoginIn,
    PrincipalOut,
    ProviderOut,
    ReleaseIn,
    RunDetail,
    RunSummary,
    SessionOut,
    StartRunIn,
    UploadOut,
    VerifyOut,
    VerifyPage,
)
from .nocache import NO_CACHE, RevalidatedStaticFiles
from .readers import andon_state_for, detail_for, summary_for
from .room import (
    Busy,
    ConfirmationRequired,
    ControlRoom,
    EditTooLarge,
    LineError,
    LiveBinding,
    NotFound,
    TooMany,
)

log = logging.getLogger("magister.server")
STATIC = Path(__file__).parent / "static"
RUN_ID = r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,99}$"
REQUEST_ID = r"^[A-Za-z0-9][A-Za-z0-9_.:\-]{0,199}$"
UPLOAD_PATH = "/api/v1/uploads"  # ADR 0026: raw bytes, with its own body cap
LINE_KEY_PARAM = r"^[a-z][a-z0-9_]{0,40}$"


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True)
class AuthContext:
    principal: Principal
    via: str  # "session", "bearer" or "header" (a trusted proxy named the person)
    session: Session | None = None
    session_id: str | None = None


@dataclass
class AppState:
    config: ServerConfig
    room: ControlRoom
    identity: IdentityProvider
    sessions: SessionStore
    limiter: FailureLimiter

    def cookie(self, request: Request) -> tuple[str, bool]:
        """Name and Secure flag of the session cookie. Secure (with the `__Host-` prefix)
        whenever the page is served over HTTPS, unless the config says otherwise."""
        secure = self.config.cookie_secure
        if secure is None:
            origin = self.config.public_origin or ""
            secure = origin.startswith("https://") or request.url.scheme == "https"
        return ("__Host-magister_session", True) if secure else ("magister_session", False)


def _state(request: Request) -> AppState:
    state: AppState = request.app.state.magister
    return state


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _check_token(state: AppState, request: Request, token: str) -> Principal:
    """A correct token is always accepted: failures are counted per client address and
    only change the answer to further failures (429 instead of 401) and stop logging them.
    Tokens are 256-bit random values, so the limit is about noise, not about guessing."""
    principal = state.identity.authenticate(_credentials(request, token))
    if principal is not None:
        return principal
    client = _client(request)
    blocked = state.limiter.blocked(client)
    state.limiter.record_failure(client)
    if blocked:
        raise ApiError(429, "rate_limited", "too many failed sign-in attempts; try again later")
    log.warning("authentication failed from %s", client)  # never the token
    raise ApiError(401, "unauthenticated", "invalid credentials")


def _credentials(request: Request, token: str | None) -> Credentials:
    headers: dict[str, tuple[str, ...]] = {}
    for name, value in request.headers.items():
        headers[name] = (*headers.get(name, ()), value)
    return Credentials(token=token, headers=headers, peer=_client(request))


def _bearer_token(request: Request) -> str | None:
    """The token of an `Authorization: Bearer` header. Other schemes (a browser may send
    Basic for http://user:pass@host URLs) are ignored, not counted as failures."""
    header = request.headers.get("authorization")
    if header is None:
        return None
    scheme, _, token = header.strip().partition(" ")
    return token.strip() if scheme.lower() == "bearer" else None


def authenticate(request: Request) -> AuthContext:
    """Bearer token, or session cookie plus CSRF token on every state-changing request."""
    state = _state(request)
    token = _bearer_token(request)
    if token is not None:
        return AuthContext(_check_token(state, request, token), "bearer")
    session_id = request.cookies.get(state.cookie(request)[0], "")
    polling = request.headers.get("x-magister-poll") == "1"
    session = state.sessions.get(session_id, touch=not polling)
    # A trusted proxy may name the person (ADR 0021). The token provider never does, so
    # with the default configuration this is always None.
    credentials = _credentials(request, None)
    ambient = state.identity.authenticate(credentials)
    if ambient is None and state.identity.asserts_identity(credentials):
        # A header claim that fails (unlisted person, untrusted address, sent twice) never
        # falls back to the cookie: whoever had the session is not the one asking now.
        if session is not None:
            state.sessions.delete(session_id)
        raise ApiError(401, "unauthenticated", "not signed in")
    if ambient is not None and (session is None or session.principal != ambient):
        if session is not None:  # someone else signed in at the proxy: drop the old session
            state.sessions.delete(session_id)
        if request.method not in SAFE_METHODS:  # changes need the session's CSRF token
            raise ApiError(403, "csrf", "missing or invalid CSRF token")
        return AuthContext(ambient, "header")
    if session is None:
        raise ApiError(401, "unauthenticated", "not signed in")
    if request.method not in SAFE_METHODS:
        csrf = request.headers.get("x-csrf-token", "")
        if not constant_time_equals(csrf, session.csrf_token):
            raise ApiError(403, "csrf", "missing or invalid CSRF token")
    return AuthContext(session.principal, "session", session, session_id)


Auth = Annotated[AuthContext, Depends(authenticate)]
RunId = Annotated[str, PathParam(pattern=RUN_ID)]
RequestId = Annotated[str, PathParam(pattern=REQUEST_ID)]


def _principal_out(p: Principal) -> PrincipalOut:
    return PrincipalOut(id=p.id, kind=p.kind.value, role=p.role.value if p.role else None)


def _session_out(ctx: AuthContext, persisted: bool) -> SessionOut:
    p = ctx.principal
    return SessionOut(
        principal=_principal_out(p),
        permissions=[perm.value for perm in Permission if p.has(perm)],  # a UI hint only
        auth="session" if ctx.via == "session" else "bearer",
        csrf_token=ctx.session.csrf_token if ctx.session else None,
        run_state_persisted=persisted,
    )


def _error(status: int, code: str, message: str) -> JSONResponse:
    body = ErrorOut.model_validate({"error": {"code": code, "message": message}})
    return JSONResponse(body.model_dump(), status_code=status)


def _install_error_handlers(app: FastAPI) -> None:
    async def api_error(_: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, ApiError)  # noqa: S101
        return _error(exc.status, exc.code, exc.message)

    async def invalid(_: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, RequestValidationError)  # noqa: S101
        # Locations and messages only: input values (a token, say) are never echoed.
        parts = [
            f"{'.'.join(str(p) for p in err.get('loc', ()))}: {err.get('msg', 'invalid')}"
            for err in exc.errors()[:10]
        ]
        return _error(422, "invalid_request", "; ".join(parts) or "invalid request")

    async def engine_error(_: Request, exc: Exception) -> JSONResponse:
        if isinstance(exc, NotFound):
            return _error(404, "not_found", str(exc))
        if isinstance(exc, Busy):
            return _error(409, "busy", str(exc))
        if isinstance(exc, TooMany):
            return _error(429, "too_many_runs", str(exc))
        if isinstance(exc, LineError):
            return _error(500, "line_error", str(exc))
        if isinstance(exc, ConfirmationRequired):
            return _error(400, "confirm_required", str(exc))
        if isinstance(exc, InputRefused):
            return _error(400, "input_refused", str(exc))
        if isinstance(exc, EditTooLarge):
            return _error(413, "too_large", str(exc))
        if isinstance(exc, PermissionDenied):
            return _error(403, "forbidden", str(exc))
        if isinstance(exc, LineStopped):
            return _error(409, "andon_pulled", str(exc))
        if isinstance(exc, ArtifactIntegrityError):
            return _error(409, "integrity", str(exc))
        if isinstance(exc, AuditIntegrityError):
            return _error(409, "audit_integrity", str(exc))
        return _error(409, "conflict", str(exc))

    async def bad_value(_: Request, exc: Exception) -> JSONResponse:
        if isinstance(exc, RecursionError):
            return _error(400, "invalid_request", "the request is nested too deeply")
        return _error(400, "invalid_request", "the request contains a value that is not JSON")

    async def internal(_: Request, exc: Exception) -> JSONResponse:
        log.error("internal error: %s", type(exc).__name__)
        return _error(500, "internal", "internal error")

    app.add_exception_handler(ApiError, api_error)
    app.add_exception_handler(RequestValidationError, invalid)
    app.add_exception_handler(MagisterError, engine_error)
    app.add_exception_handler(RecursionError, bad_value)
    app.add_exception_handler(ValueError, bad_value)
    app.add_exception_handler(TypeError, bad_value)
    app.add_exception_handler(Exception, internal)


_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorOut} for code in (400, 401, 403, 404, 409, 413, 422, 429)
}


def _open_session(
    state: AppState, request: Request, response: Response, principal: Principal
) -> AuthContext:
    name, secure = state.cookie(request)
    old = request.cookies.get(name)
    if old:
        state.sessions.delete(old)
    session_id, session = state.sessions.create(principal)
    response.set_cookie(
        name,
        session_id,
        max_age=state.config.session_max_hours * 3600,
        path="/",
        secure=secure,
        httponly=True,
        samesite="strict",
    )
    return AuthContext(principal, "session", session, session_id)


def _api_router() -> APIRouter:
    api = APIRouter(prefix="/api/v1", responses=_ERRORS)

    # ---------------------------------------------------------------- session
    @api.post("/session", tags=["session"])
    def sign_in(body: LoginIn, request: Request, response: Response) -> SessionOut:
        """Exchange a token for an HTTP-only session cookie and a CSRF token."""
        state = _state(request)
        principal = _check_token(state, request, body.token)
        if principal.kind is not PrincipalKind.HUMAN:
            raise ApiError(
                403, "forbidden", "only people sign in to the page; scripts use a Bearer token"
            )
        return _session_out(
            _open_session(state, request, response, principal), state.room.persistent
        )

    @api.get("/session", tags=["session"])
    def whoami(ctx: Auth, request: Request, response: Response) -> SessionOut:
        state = _state(request)
        if ctx.via == "header":  # named by the trusted proxy: open a session (and CSRF token)
            site = request.headers.get("sec-fetch-site")
            if site is not None and site not in ("same-origin", "none"):
                # A cross-site navigation must not replace the person's session.
                raise ApiError(403, "cross_origin", "open the Control Room from its own page")
            ctx = _open_session(state, request, response, ctx.principal)
        return _session_out(ctx, state.room.persistent)

    @api.delete("/session", tags=["session"], status_code=204)
    def sign_out(ctx: Auth, request: Request) -> Response:
        state = _state(request)
        if ctx.session_id:
            state.sessions.delete(ctx.session_id)
        response = Response(status_code=204)
        name, secure = state.cookie(request)
        response.delete_cookie(
            name,
            path="/",
            secure=secure,
            httponly=True,
            samesite="strict",
        )
        return response

    # ------------------------------------------------------------------ lines
    @api.get("/lines", tags=["lines"])
    def lines(ctx: Auth, request: Request) -> list[LineOut]:
        room = _state(request).room
        return [room.line_out(spec) for spec in room.lines.values()]

    # ------------------------------------------------------------------- runs
    @api.get("/runs", tags=["runs"])
    def runs(ctx: Auth, request: Request) -> list[RunSummary]:
        return [summary_for(ctx.principal, s) for s in _state(request).room.summaries()]

    @api.post("/runs", tags=["runs"], status_code=201)
    def start_run(body: StartRunIn, ctx: Auth, request: Request) -> RunSummary:
        """Start a run. A line with a real model needs a manager or an architect and
        `confirm_live: true` (ADR 0010)."""
        room = _state(request).room
        run = room.start_run(
            ctx.principal,
            body.line,
            confirm_live=body.confirm_live is True,
            uploads=body.uploads,
            confirm_live_inputs=body.confirm_live_inputs is True,
        )
        return room.summary(run)

    @api.post("/uploads", tags=["runs"], status_code=201)
    async def upload(
        ctx: Auth,
        request: Request,
        line: Annotated[str, Query(pattern=LINE_KEY_PARAM)],
        name: Annotated[str, Query(min_length=1, max_length=255)],
    ) -> UploadOut:
        """ADR 0026: one file for a run of `line`, as the raw request body (not JSON), with
        its file name in `name` and its type in Content-Type. The server checks its type and
        limits and reads its text (xlsx, docx and pdf in an isolated process). Answers with a
        single-use `upload_id` for `POST /runs` (`uploads`). Nothing is recorded until the run
        starts."""
        raw = await request.body()
        media_type = request.headers.get("content-type", "")[:200]
        room = _state(request).room
        return await run_in_threadpool(
            room.upload, ctx.principal, line, name=name, media_type=media_type, raw=raw
        )

    # ----------------------------------------------------------------- models
    @api.get("/models", tags=["lines"])
    def models(ctx: Auth, request: Request) -> list[ProviderOut]:
        """Configured model providers: names, models and whether a key is present. Managers
        and architects only; never a key (ADR 0010)."""
        return _state(request).room.models(ctx.principal)

    @api.get("/runs/{run_id}", tags=["runs"])
    def run_detail(
        run_id: RunId,
        ctx: Auth,
        request: Request,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=1000)] = 500,
        types: Annotated[str, Query(max_length=200, pattern=r"^[a-z_.,]*$")] = "",
    ) -> RunDetail:
        """One page of the timeline, oldest first; `types` filters by record type prefixes,
        comma-separated (`gate.,andon.`)."""
        prefixes = tuple(t for t in types.split(",") if t)
        detail = _state(request).room.detail(run_id, offset=offset, limit=limit, types=prefixes)
        return detail_for(ctx.principal, detail)

    # ------------------------------------------------------------------ gates
    @api.get("/gates", tags=["gates"])
    def gate_queue(ctx: Auth, request: Request) -> list[GateQueueItem]:
        return _state(request).room.gate_queue()

    @api.get("/runs/{run_id}/gate", tags=["gates"])
    def gate_detail(run_id: RunId, ctx: Auth, request: Request) -> GateDetail:
        return _state(request).room.gate_detail(run_id)

    @api.post("/runs/{run_id}/gates/{request_id}/decision", tags=["gates"])
    def decide(
        run_id: RunId, request_id: RequestId, body: DecisionIn, ctx: Auth, request: Request
    ) -> RunSummary:
        """Decide at a gate. `seen_sha256` must equal the hashes of the content shown;
        `seen_context_sha256`, if given, binds other artifacts shown in full (ADR 0009)."""
        room = _state(request).room
        run = room.decide(
            run_id,
            request_id,
            ctx.principal,
            decision=body.decision,
            note=body.note,
            seen_sha256=body.seen_sha256,
            replacements=body.replacements,
            seen_context_sha256=body.seen_context_sha256,
            unseen_context=body.unseen_context,
            seen_evaluation_sha256=body.seen_evaluation_sha256,
            unopened=body.unopened,
            opened=body.opened,
            seen_writes_sha256=body.seen_writes_sha256,
        )
        return room.summary(run)

    # ------------------------------------------------------------------ Andon
    @api.post("/runs/{run_id}/andon", tags=["andon"])
    def pull_andon(run_id: RunId, body: AndonIn, ctx: Auth, request: Request) -> RunSummary:
        room = _state(request).room
        return room.summary(room.pull_andon(run_id, ctx.principal, body.reason))

    @api.post("/runs/{run_id}/andon/release", tags=["andon"])
    def release_andon(run_id: RunId, body: ReleaseIn, ctx: Auth, request: Request) -> RunSummary:
        room = _state(request).room
        run = room.release_andon(run_id, ctx.principal, body.reason, body.extra_budget_usd)
        return room.summary(run)

    def andon_state(room: ControlRoom) -> AndonStateOut:
        active = [r for r in room.live_runs() if r.status not in TERMINAL]
        return AndonStateOut(
            global_andon=room.global_andon(),
            runs=[room.summary(r) for r in active],
            control_chain=room.engine.control_chain_id,
        )

    @api.get("/andon", tags=["andon"])
    def andon(ctx: Auth, request: Request) -> AndonStateOut:
        return andon_state_for(ctx.principal, andon_state(_state(request).room))

    @api.post("/andon", tags=["andon"])
    def pull_global(body: AndonIn, ctx: Auth, request: Request) -> AndonStateOut:
        room = _state(request).room
        room.pull_global_andon(ctx.principal, body.reason)
        return andon_state(room)

    @api.post("/andon/release", tags=["andon"])
    def release_global(body: AndonIn, ctx: Auth, request: Request) -> AndonStateOut:
        room = _state(request).room
        room.release_global_andon(ctx.principal, body.reason)
        return andon_state(room)

    # ------------------------------------------------------------------ audit
    @api.get("/runs/{run_id}/audit/verify", tags=["audit"])
    def verify_run(run_id: RunId, ctx: Auth, request: Request) -> VerifyOut:
        return _state(request).room.verify(run_id)

    @api.get("/audit/verify", tags=["audit"])
    def verify_all(
        ctx: Auth,
        request: Request,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> VerifyPage:
        return _state(request).room.verify_page(offset, limit)

    return api


def _metrics(room: ControlRoom) -> str:
    """Aggregate counts only: no ids, names, notes or amounts per run."""
    counts: dict[str, int] = {}
    for run in room.live_runs():
        counts[run.status.value] = counts.get(run.status.value, 0) + 1
    lines = [
        "# HELP magister_live_runs Runs held in memory by this process, by status.",
        "# TYPE magister_live_runs gauge",
        *(f'magister_live_runs{{status="{s}"}} {n}' for s, n in sorted(counts.items())),
        "# HELP magister_pending_gates Gate requests waiting for a human.",
        "# TYPE magister_pending_gates gauge",
        f"magister_pending_gates {len(room.gate_queue())}",
        "# HELP magister_global_andon 1 if the line-wide Andon is pulled.",
        "# TYPE magister_global_andon gauge",
        f"magister_global_andon {1 if room.global_andon() else 0}",
    ]
    return "\n".join(lines) + "\n"


def create_app(
    config: ServerConfig,
    *,
    audit_key: bytes,
    store: AuditStore,
    lines: Mapping[str, LineSpec],
    workspace_dir: Path,
    hsts: bool = False,
    live: Mapping[str, LiveBinding] | None = None,
    providers: Sequence[ProviderOut] = (),
    on_shutdown: Sequence[Callable[[], None]] = (),
    state_store: RunStateStore | None = None,
    identity: IdentityProvider | None = None,
    hook_secrets: SecretsProvider | None = None,
    demo: bool = False,
    protected: Sequence[Path] = (),
) -> FastAPI:
    """HSTS is on with `hsts` or whenever the config's public origin is not loopback.
    `live`: lines opted in to a real model (ADR 0010); `providers`: what `/models` shows.
    `state_store` (ADR 0013): live runs are saved there and the runs saved by an earlier
    process are restored now, before the app serves anything.
    `identity`: who is making a request (ADR 0021); default: the config's token digests.
    `config.connectors` (ADR 0031) are opened and checked here, whoever builds the app;
    `protected`: more paths their folders may not overlap (the audit database)."""
    connectors = _open_connectors(
        config, lines, live, demo=demo, protected=[*protected, workspace_dir]
    )
    try:
        return _create_app(
            config,
            audit_key=audit_key,
            store=store,
            lines=lines,
            workspace_dir=workspace_dir,
            hsts=hsts,
            live=live,
            providers=providers,
            on_shutdown=[*on_shutdown, connectors.close],
            state_store=state_store,
            identity=identity,
            hook_secrets=hook_secrets,
            demo=demo,
            connectors=connectors,
        )
    except BaseException:
        connectors.close()
        raise


def _open_connectors(
    config: ServerConfig,
    lines: Mapping[str, LineSpec],
    live: Mapping[str, LiveBinding] | None,
    *,
    demo: bool,
    protected: Sequence[Path],
) -> OpenConnectors:
    """ADR 0031, decisions 2, 3 and 9. ConfigError stops the server; no message has a path."""
    if demo and config.connectors:
        raise ConfigError("connectors: refused in demo mode (a demo person approves nothing)")
    try:
        check_lines(config.connectors, lines, live)
        return open_connectors(config.connectors, protected=[*config.protected_paths(), *protected])
    except ConnectorSetupError as exc:
        raise ConfigError(f"connectors: {exc}") from None


def _create_app(
    config: ServerConfig,
    *,
    audit_key: bytes,
    store: AuditStore,
    lines: Mapping[str, LineSpec],
    workspace_dir: Path,
    hsts: bool,
    live: Mapping[str, LiveBinding] | None,
    providers: Sequence[ProviderOut],
    on_shutdown: Sequence[Callable[[], None]],
    state_store: RunStateStore | None,
    identity: IdentityProvider | None,
    hook_secrets: SecretsProvider | None,
    demo: bool,
    connectors: OpenConnectors,
) -> FastAPI:
    hsts = hsts or config.remote
    if identity is None:
        identity = TokenDigestIdentity(config.principals)
    hooks = build_hooks(config, hook_secrets, demo=demo)
    if hooks is not None:  # ADR 0029: the store offers every stored record to the hooks
        store = observe(store, hooks)
    room = ControlRoom(
        principals=list(identity.principals()),
        lines=lines,
        store=store,
        audit_key=audit_key,
        workspace_dir=workspace_dir,
        max_active_runs=config.max_active_runs,
        max_active_runs_per_principal=config.max_active_runs_per_principal,
        live=live,
        providers=providers,
        state_store=state_store,
        demo_pace_ms=config.demo_pace_ms,
        max_edit_bytes=config.max_edit_bytes,
        extraction_timeout_s=config.extraction_timeout_s,
        connectors=connectors,
    )
    if hooks is not None:
        room.hooks = hooks
        hooks.line_info = room.hook_line
        for key in lines:  # ADR 0029, decision 4: such runs are notified without a link
            if not LINE_KEY_RE.fullmatch(key):
                log.warning(
                    "hooks: line key %r is not of the form %s: its notifications carry "
                    "no run id and no link",
                    key[:60],
                    LINE_KEY_RE.pattern,
                )
    if state_store is not None:
        room.restore()
    if hooks is not None:
        # Only now, after restore has settled the control chain, may deliveries be recorded
        # (ADR 0029, decision 6 and review B3); then pending gates are notified once more.
        hooks.bind(room.engine)
        again = hooks.renotify_pending(room.engine.runs())
        if again:
            log.warning("hooks: %d pending gate notification(s) sent again after restart", again)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        room.close()  # pending refusal counts go to the audit chains
        if hooks is not None:
            hooks.close(timeout=10.0)
        for close in on_shutdown:
            close()

    app = FastAPI(
        lifespan=lifespan,
        title="Magister Control Room",
        version=__version__,
        description="Human control of Magister lines: gates, Andon, cost and audit (ADR 0006).",
        docs_url=None,  # Swagger UI loads assets from a CDN; the OpenAPI document stays
        redoc_url=None,
        openapi_url="/api/v1/openapi.json",
    )
    app.state.magister = AppState(
        config=config,
        room=room,
        identity=identity,
        sessions=SessionStore(
            idle_seconds=config.session_idle_minutes * 60,
            max_age_seconds=config.session_max_hours * 3600,
        ),
        limiter=FailureLimiter(
            limit=config.auth_failure_limit, window_seconds=config.auth_failure_window_seconds
        ),
    )
    _install_error_handlers(app)
    app.include_router(_api_router())
    from .visual import mount_visual  # read-only visual views (docs/control-room.md)

    mount_visual(app)

    @app.get("/healthz", tags=["ops"])
    def healthz() -> HealthOut:
        return HealthOut(status="ok")

    @app.get("/metrics", tags=["ops"], response_class=PlainTextResponse)
    def metrics(ctx: Auth, request: Request) -> PlainTextResponse:
        return PlainTextResponse(
            _metrics(_state(request).room), media_type="text/plain; version=0.0.4"
        )

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(
            STATIC / "index.html", media_type="text/html; charset=utf-8", headers=NO_CACHE
        )

    app.mount("/static", RevalidatedStaticFiles(directory=STATIC), name="static")
    app.add_middleware(TelemetryMiddleware)
    app.add_middleware(
        SecurityMiddleware,
        public_origin=config.public_origin,
        max_body=config.max_body_bytes,
        hsts=hsts,
        # ADR 0026: the upload route's cap is the largest file a hosted line accepts
        route_caps={UPLOAD_PATH: room.max_upload_bytes() or config.max_body_bytes},
    )
    return app


def build_hooks(
    config: ServerConfig,
    secrets: SecretsProvider | None = None,
    *,
    demo: bool = False,
    environ: Mapping[str, str] | None = None,
) -> HookDispatcher | None:
    """The observer hooks of the config (ADR 0029), or None. Off in demo mode unless
    `hooks.in_demo` is set. Fails closed (ConfigError) on a missing or unusable secret."""
    cfg = config.hooks
    if cfg is None:
        return None
    if demo and not cfg.in_demo:
        log.warning("hooks are configured but off in demo mode (set hooks.in_demo to send)")
        return None
    try:
        if secrets is None:
            secrets = build_secrets_provider(
                cfg.secrets.provider,
                directory=cfg.secrets.dir,
                environ=environ,
                allow_unchecked=cfg.secrets.allow_unchecked_permissions,
            )
        return HookDispatcher(
            hooks_from_config(cfg, secrets),
            allowed_hosts=cfg.allowed_hosts,
            allow_private_addresses=cfg.allow_private_addresses,
            link_base=cfg.link_base or config.public_origin,
        )
    except (HookConfigError, SecretsError) as exc:
        raise ConfigError(f"hooks: {exc}") from None


def app_from_config(
    config: ServerConfig,
    *,
    db: Path,
    environ: Mapping[str, str] | None = None,
    remote: bool,
    bind_host: str | None = None,
    peer_is_direct: bool = False,
    demo: bool = False,
) -> FastAPI:
    """Assemble the app from a config file's settings: key, audit store, installed lines.
    `bind_host`: the address the server listens on. `peer_is_direct`: the launcher states
    that the ASGI server will not rewrite the client address from X-Forwarded-For (needed
    by the trusted-header identity, ADR 0021; `magister serve` sets it)."""
    try:
        identity = build_identity(
            config.identity,
            config.principals,
            bind_host=bind_host,
            peer_is_direct=peer_is_direct,
            environ=environ,
        )
    except (IdentityConfigError, ValueError) as exc:
        raise ConfigError(str(exc)) from None
    key = load_audit_key(config, environ)
    found, problems = discover_lines()
    for problem in problems:
        log.warning("%s", problem)
    found = {**found, **yaml_lines(config, set(found))}
    if config.lines is not None:
        unknown = sorted(set(config.lines) - set(found))
        for name in unknown:
            log.warning("line '%s' is in the config but not installed", name)
        found = {k: v for k, v in found.items() if k in config.lines}
    found, live, providers, registry = live_setup(config, found, db=db, environ=environ)
    workspace = config.workspace_dir or Path(tempfile.mkdtemp(prefix="magister-serve-"))
    workspace.mkdir(parents=True, exist_ok=True)
    closers: list[Callable[[], None]] = [registry.close] if registry is not None else []
    state_store = None
    if config.persist_runs:  # ADR 0013: the state lives next to the audit chain
        try:
            state_store = SqliteRunStateStore(db)
        except StateSchemaError as exc:
            raise ConfigError(f"persist_runs: {exc}") from None
        closers.append(state_store.close)
    return create_app(
        config,
        audit_key=key,
        store=SqliteAuditStore(db),
        lines=found,
        workspace_dir=workspace,
        hsts=remote,
        live=live,
        providers=providers,
        on_shutdown=closers,
        state_store=state_store,
        identity=identity,
        hook_secrets=_hook_secrets(config, environ),
        demo=demo,
        protected=[db],
    )


def yaml_lines(config: ServerConfig, taken: set[str]) -> dict[str, LineSpec]:
    """The lines of `line_files` (ADR 0028): each a simulated key and, when its worst case can
    be computed, a `<name>_live` key. A file that fails to load, or a key that a pack or another
    file already uses, stops the server (never skipped, never guessed)."""
    from ..yamlline import YamlLine, line_specs

    out: dict[str, LineSpec] = {}
    for entry in config.line_files:
        shown = entry.file.name
        try:
            loaded = YamlLine.load(entry.file, handlers=entry.handlers, answers=entry.answers)
            specs, no_live = line_specs(
                loaded, title=entry.title, description=entry.description, initial=entry.initial
            )
        except MagisterError as exc:
            raise ConfigError(f"line_files: {shown}: {exc}") from None
        for key in specs:
            if key in taken or key in out:
                raise ConfigError(f"line_files: {shown}: line '{key}' is already defined")
        if no_live:
            log.info("line '%s' has no live variant: %s", loaded.line.name, no_live)
        out.update(specs)
    return out


def _hook_secrets(
    config: ServerConfig, environ: Mapping[str, str] | None
) -> SecretsProvider | None:
    cfg = config.hooks
    if cfg is None:
        return None
    try:
        return build_secrets_provider(
            cfg.secrets.provider,
            directory=cfg.secrets.dir,
            environ=environ,
            allow_unchecked=cfg.secrets.allow_unchecked_permissions,
        )
    except SecretsError as exc:
        raise ConfigError(f"hooks: {exc}") from None


def live_setup(
    config: ServerConfig,
    found: Mapping[str, LineSpec],
    *,
    db: Path,
    environ: Mapping[str, str] | None = None,
) -> tuple[dict[str, LineSpec], dict[str, LiveBinding], list[ProviderOut], Any]:
    """Explicit opt-in of live lines (ADR 0010). Live variants not named in `live_lines` are
    dropped; every named one must be installed, have a live variant, use a configured provider
    with a usable key, and have a bound on spend (a run budget or a provider cap). Anything
    else stops the server (fail closed). The provider spend ledger lives in `db`; the
    returned model registry (None without live lines) holds it open until `close()`."""
    lines = dict(found)
    wanted = dict(config.live_lines or {})
    for key, spec in found.items():
        if spec.live_variant and key not in wanted:
            log.info("line '%s' needs a real model and is not in live_lines: not hosted", key)
            del lines[key]
    if not wanted:
        return lines, {}, [], None
    try:
        importlib.import_module("httpx")
    except ImportError:
        raise ConfigError("live_lines need the live extra: pip install 'magister[live]'") from None
    from ..live import ModelRegistry, resolve_path
    from ..live.config import ModelsConfigError

    env = dict(os.environ if environ is None else environ)
    path = config.models_config or resolve_path(None, env)
    try:
        registry = ModelRegistry.from_file(path, env, ledger=db)
    except ModelsConfigError as exc:
        raise ConfigError(f"live_lines: {exc}") from None
    except sqlite3.Error as exc:
        raise ConfigError(
            f"live_lines: cannot open the spend ledger ({type(exc).__name__})"
        ) from None
    try:
        live = _bind_live_lines(wanted, lines, registry)
    except BaseException:
        registry.close()
        raise
    providers = [
        ProviderOut(
            provider=name,
            model=registry.provider(name).model,
            key_present=registry.provider(name).key is not None,
        )
        for name in registry.names()
    ]
    return lines, live, providers, registry


def _bind_live_lines(
    wanted: Mapping[str, Any], lines: Mapping[str, LineSpec], registry: Any
) -> dict[str, LiveBinding]:
    from ..live.config import ModelsConfigError

    live: dict[str, LiveBinding] = {}
    for key, entry in sorted(wanted.items()):
        chosen_spec = lines.get(key)
        if chosen_spec is None:
            raise ConfigError(f"live_lines: line '{key}' is not installed (or not in lines)")
        if not chosen_spec.live_variant:
            raise ConfigError(f"live_lines: line '{key}' has no live variant (build_live)")
        try:
            provider = registry.provider(entry.provider)
            probe = registry.adapter(entry.provider, model=entry.model)  # key, URL, model
            # ADR 0023: every model a station of the line names must resolve, at startup.
            registry.router(entry.provider, model=entry.model).check_line(chosen_spec.line)
        except ModelsConfigError as exc:
            raise ConfigError(f"live_lines: line '{key}': {exc}") from None
        model = str(getattr(probe, "model", "") or entry.model or provider.model or "")
        # The line's own budget_usd is the simulator's; a real model gets the line's worst
        # case, each station priced with the model it is routed to (magister.budget).
        worst = worst_case(
            chosen_spec.line,
            registry.router(entry.provider, model=entry.model),
            prompt_bytes=chosen_spec.live_prompt_bytes,
            asks_per_run=chosen_spec.live_asks_per_run,
            json_repairs=chosen_spec.live_json_repairs,
            station_prompt_bytes=chosen_spec.live_station_prompt_bytes,
            station_json_repairs=chosen_spec.live_station_json_repairs,
        )
        if entry.budget_usd is None:
            budget = default_budget_usd(worst)
        else:
            budget = float(entry.budget_usd)
            if budget < worst.total_usd and not entry.allow_low_budget:
                raise ConfigError(
                    f"live_lines: line '{key}': budget_usd {budget:g} is below the line's "
                    f"worst case with this model (${worst.total_usd:.4f}), so a normal run could "
                    "stop before it ends: raise it, leave it out (the worst case is then used) "
                    "or set allow_low_budget: true"
                )
        log.info("live line '%s': %s; run budget $%.4f", key, worst.describe(), budget)
        cap = provider.config.budget_usd  # the provider's spending cap (all runs)
        if cap is not None and float(cap) < worst.total_usd:
            # Not refused (ADR 0024): with prices, pm's worst case is above a typical cap. The
            # cap still holds; a run may stop at it halfway, waiting for a manager (exit 3).
            log.warning(
                "WARNING: live line '%s': provider '%s' has a spending cap of $%.4f, below the "
                "line's worst case of $%.4f: a run may stop halfway at the cap "
                "(Andon provider_budget_exceeded, exit 3)",
                key,
                entry.provider,
                float(cap),
                worst.total_usd,
            )

        def make(name: str = entry.provider, chosen: str | None = entry.model) -> Any:
            return registry.router(name, model=chosen)  # one adapter per station model

        live[key] = LiveBinding(
            provider=entry.provider,
            model=model,
            budget_usd=budget,
            adapter=make,
            accept_inputs=entry.accept_live_inputs,
        )
    return live
