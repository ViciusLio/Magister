# ADR 0006 — Control Room v0 (web service for the three human roles)

- Status: **Accepted** (2026-12-04) by the Architect, with the changes the
  [evaluation of 2026-12-04](EVALUATION-2026-12-04.md) asked for (see "Amendments"). Proposed
  2026-12-03. A second-model security review (2026-12-04) found no break of gates, roles or
  audit; its findings (M1-M4, L1-L8) are fixed as described below, each with a regression test
  (`tests/server/test_review_fixes.py` and the tests named in the sections).
- Date: 2026-12-03
- Depends on: ADR 0002, ADR 0003, ADR 0004

## Context
Gates, Andon and audit exist in the engine, but only Python code can use them. The humans
need a place to work: validators decide gates, managers watch cost and pull or release the
Andon, architects see the lines. The owner works from a phone, so the first screen is a
380 px wide one. `docs/security/threat-model.md` says real authentication belongs to the
service layer: this ADR defines that layer for v0.

## Scope of v0
- A Python web service in the core package behind the optional extra `magister[server]`
  (FastAPI + uvicorn), started with `magister serve`. The core without the extra imports and
  works as before; the server is never imported by the engine.
- The engine runs **in the server process**: one `Engine` hosts every run, with the configured
  `directory` of registered principals and an HMAC `audit_key`.
- Lines are discovered through the entry point group `magister.lines` (like demos, ADR 0004).
  The object is a callable returning a `magister.hosting.LineSpec`: name, title, description,
  the line definition, whether its model is simulated, and `build(workspace)` which returns the
  handlers, the LLM adapter and the initial data of **one** run, bound to a fresh workspace
  folder. The data pack registers `retail_sales` with the simulated model and **no personas**:
  people decide at the gates.
- Screens (one page, vanilla JS, no build step, no CDN, Italian and English, light and dark):
  runs overview, approval queue with gate review, run detail with audit timeline, cost per
  station/model and server-side verification, Andon (one run or all, release with extra budget,
  confirmation step), read-only lines view. Polling every few seconds; no websockets.
- JSON REST API under `/api/v1`, OpenAPI at `/api/v1/openapi.json`, one error format
  `{"error": {"code", "message"}}`, `/healthz`, and an authenticated `/metrics` text endpoint
  with aggregate counts only.

## Threat model (additions to docs/security/threat-model.md)
Assets: the gate decisions (who approved what content), the Andon, the audit chain, the
tokens. Adversaries considered:
1. **A web attacker** on another origin while a user is logged in: CSRF, clickjacking,
   DNS rebinding against `127.0.0.1`, XSS through hostile artifact content or notes.
2. **A network attacker** between phone and server: only mitigated by TLS, which v0 delegates
   to a TLS-terminating reverse proxy; the server refuses non-loopback binds without
   `--allow-remote` and an `https://` `public_origin` in the config.
3. **An authenticated principal exceeding their role** (a validator pulling the Andon, a
   manager approving, the starter approving their own run, an editor approving their own edit,
   an agent or system token deciding): the web layer never decides; it calls the engine, which
   refuses and writes the refusal into the run's audit chain.
4. **A token guesser**: rate limit on authentication failures per client address.
5. **Content swapped under the reviewer's eyes**: the page hashes the exact artifact text it
   received and displays, and sends those hashes as `seen_sha256`; the engine refuses the
   decision if they differ from the gate request.
6. **Someone with write access to the database file**: detected by HMAC per record
   (`audit_key`) and, for live runs, by comparing with the head held in memory
   (`expect_head`). Persisted runs from earlier processes are verified without an anchor and
   the UI says so.

Not addressed in v0 (see "Out of scope"): a compromised server host or Python environment,
malicious installed packs (installed code is trusted, as handlers are), denial of service
beyond body-size and auth-failure limits, insider collusion between two validators.

## Identity and authentication
- A YAML config maps API tokens to principals: `id`, `kind` (`human`, `agent` or `system`)
  and, for humans, `role`. The file stores only the **SHA-256 hex digest** of each token;
  duplicate ids or digests are refused. `magister serve --hash-token` generates a random token
  (or hashes one read from standard input, never from the command line) and prints the digest.
  Tokens shorter than 32 characters are refused when hashing.
- A presented token is hashed and compared with **every** configured digest using
  `hmac.compare_digest`, without an early exit. Tokens are never logged, echoed, put in URLs
  or in span attributes; query-string tokens are not accepted.
- All configured principals (all kinds) are passed to `Engine(directory=...)`, which checks
  humans against it; `audit_key` comes from
  `MAGISTER_AUDIT_KEY` or a key file (at least 32 bytes; a key file readable by group or
  others is refused). The server does not start without a key.
- Two ways to authenticate:
  - `Authorization: Bearer <token>` for scripts (not sent automatically by browsers, so it
    needs no CSRF token);
  - a session for the browser: `POST /api/v1/session` with the token returns a random session
    id in an **HTTP-only, SameSite=Strict** cookie plus a CSRF token. The cookie is `Secure`
    and `__Host-` prefixed whenever the page is served over HTTPS (always with
    `--allow-remote`); on plain-HTTP loopback it cannot be `Secure`, because some browsers
    refuse such cookies on `http://127.0.0.1`. Sessions are in memory, expire (idle and
    absolute limits) and end on logout or restart. Only **humans** get cookie sessions (agents
    and systems use Bearer tokens), at most **5 per principal** (a new one evicts that
    principal's oldest, never anyone else's), and background polling (`X-Magister-Poll: 1`)
    does not extend the idle timeout.
- CSRF: every state-changing request authenticated by cookie must carry `X-CSRF-Token`
  equal to the session's token (constant-time compare). Independently, any state-changing
  request whose `Origin` is not the server's own origin, or whose `Sec-Fetch-Site` is
  `cross-site`, is refused.
- Failed authentications: after 10 failures per client address in 5 minutes, further
  **failures** are answered 429 and no longer logged. A **correct token is always accepted**
  (no lockout of a person by someone else's guesses); tokens are 256-bit random values, so the
  limit is about noise, not about guessing. Authorization headers other than `Bearer` (a
  browser sends `Basic` for `http://user:pass@host` URLs) are ignored, not counted.
- **Remote mode**: whenever `public_origin` is not a loopback address (whatever the bind
  address), the origin must be `https://`, `cookie_secure: false` is refused, HSTS is sent and
  uvicorn trusts `X-Forwarded-For`/`-Proto` from `127.0.0.1` (the proxy). The proxy must
  **overwrite** `X-Forwarded-For` with the client address, never append to a client-supplied
  one (see docs/control-room.md for nginx and Caddy).

## Authorisation
The web layer authenticates; **the engine authorises**. Every action calls the engine
(`Engine.start`, `decide`, `pull_andon`, `release_andon`, `pull_global_andon`,
`release_global_andon`) with the authenticated `Principal`; `PermissionDenied` becomes 403.
Buttons a role cannot use are hidden, but the server never relies on it. Reading (runs, gates,
lines, audit) is allowed to every authenticated principal in v0: the engine has no read
permissions, and the ADR does not invent a second policy in the web layer.

## Engine changes (smallest needed, with tests)
1. `Engine.start(..., handlers=None, llm=None, simulated=None)`: per-run handlers, model adapter
   and simulation flag, so one engine (one directory, one global Andon, one audit store) can
   host runs that each need their own workspace and stateful simulated model, and simulated
   runs stay flagged `simulated=true`. Handlers are still checked against the line.
   *Amended 2026-12-04:* the Control Room's runs are decided by real people, so flagging them
   `simulated=true` was misleading. [ADR 0008](0008-run-provenance-model-and-people.md)
   (Proposed) splits the flag: hosted runs record `model_simulated: true`,
   `people_simulated: false`, and `simulated: false`.
   `Engine.check_can_start(principal)` exposes the checks `start` makes, so the host refuses
   before preparing a workspace.
2. Refused Andon actions are recorded as `andon.denied`, like refused gate decisions
   (`gate.decision_denied`). A refused **global** Andon action concerns no single run: it is
   written once in the engine's **control chain** (`control-<id>`, created on first use,
   starting with `run.started` for line `magister.control`, HMAC-signed like run chains),
   which also records every global pull and release.
3. **Refusals cannot flood a chain**: identical refusals (same chain, principal, type and
   action or reason) are written once per window (`denial_window_seconds`, default 60); the
   next record carries `repeats_not_recorded`, and the counts still pending are written just
   before a run's closing record. No refusal is lost; their number is bounded per window.
4. **The audit record comes first**: `decide` plans the outcome (edited artifacts are prepared
   but not stored, `ArtifactStore.prepare`/`insert`), writes `artifact.edited`/`gate.decided`,
   and only then changes the run; `release_andon` and the global pull/release write their
   record before changing state. If the chain cannot be written, nothing changes. (With
   several edits in one decision, a failure between records can leave an `artifact.edited`
   without its `gate.decided`; the run itself is unchanged.) A global pull is never undone:
   if a run's own record cannot be written, it is stopped anyway and the call reports it.
5. A per-run halt that arrives after the stop was released does nothing (found by the review's
   race probe: a global pull racing a global release could leave a run STOPPED with no Andon).
6. `AuditLog.snapshot()` reads records and head together under the append lock, so
   verification never raises a false alarm while a run is being written to.
Nothing about gates, separation of duties, hashing or sealing is relaxed.

## What is persisted
- **Persisted** (SQLite, `--db`): the audit chain of every run, append-only with HMAC.
- **In memory only**: run state (status, artifacts, pending gate, budget), the global Andon
  flag, sessions, rate-limit counters. **A restart loses live runs**: they cannot be resumed;
  their audit chains stay and are shown as "interrupted" history, verifiable but not
  anchored. The UI shows this limit permanently.
- Run workspaces (files written by tools) live in a folder (`workspace_dir`, default a new
  temporary folder) and are not cleaned by the server.
- Limits: at most `max_active_runs` (50) runs not yet ended, `max_active_runs_per_principal`
  (10) per principal; refused starts are logged. Persisted history is shown only after its
  chain verifies with the key (a forged or malformed chain shows as `unreadable`). The run
  timeline is paged (oldest first, `offset`/`limit`) and filterable by record type;
  `/audit/verify` is paged.

## API (v1)
| Method and path | Who (decided by the engine) |
|---|---|
| `POST/GET/DELETE /api/v1/session` | anyone with a valid token |
| `GET /api/v1/lines`, `GET /api/v1/runs`, `GET /api/v1/runs/{id}` | authenticated |
| `POST /api/v1/runs` `{line}` | `Engine.start` (humans and systems; agents refused) |
| `GET /api/v1/gates`, `GET /api/v1/runs/{id}/gate` | authenticated |
| `POST /api/v1/runs/{id}/gates/{request}/decision` | `Engine.decide` |
| `POST /api/v1/runs/{id}/andon`, `.../andon/release` | `Engine.pull_andon`, `release_andon` |
| `GET/POST /api/v1/andon`, `POST /api/v1/andon/release` | global Andon on the engine |
| `GET /api/v1/runs/{id}/audit/verify`, `GET /api/v1/audit/verify` | authenticated |
| `GET /healthz` (public), `GET /metrics` (authenticated) | |

Decisions require `seen_sha256`; edits carry the replacement as JSON **text** per artifact,
parsed by the server (no `NaN`), so numbers are never rounded by the browser. Andon actions
require `"confirm": true`.

## Browser hardening
- CSP `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:;
  connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`,
  COOP/CORP same-origin, `Cache-Control: no-store` on the API, HSTS when remote.
- No CORS middleware at all (no wildcard). Host header checked against the loopback names or
  the configured `public_origin` (DNS rebinding).
- Request bodies capped (256 KiB by default) also when chunked; deeply nested JSON refused.
  The Host header must be a host name or bracketed IPv6 address with an optional numeric port
  (no user info). Known limit: a client that sends half a body and waits holds a connection
  (the server reads bodies without a timeout); the TLS proxy's timeouts and connection limits
  are the defence (documented).
- Invisible and direction-changing characters in reviewed content and in the timeline are
  shown as visible `\u{XXXX}` codes, with a warning on the artifact.
- The JS inserts every server value with `textContent` or DOM APIs; a test fails if the code
  uses `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write` or `eval`.
- FastAPI's Swagger UI is disabled (it loads assets from a CDN); the OpenAPI JSON stays.

## Observability
One OpenTelemetry span per API request (`opentelemetry-api` only, no SDK in the extra) with
method, route template and status code. No payloads, notes, tokens or principal ids in
attributes. The engine's own spans nest inside.

## Out of scope for v0 (explicitly)
- OIDC/SSO, MFA, token rotation without restart, per-run read permissions, multi-tenancy.
  A possible path for remote mode is an OIDC-fronting proxy (for example oauth2-proxy) in
  front of the server instead of token sessions; not designed yet.
- Read permissions: **every authenticated principal, agent tokens included, can read every
  run, gate content and audit timeline.** Acceptable on loopback; give agent tokens out with
  that in mind once the server is remote.
- Persistence of run state and resuming runs after a restart; Postgres.
- TLS inside the server (use a reverse proxy), HA or multiple workers (state is per process:
  run uvicorn with **one** worker).
- Editing lines from the UI, waivers, gate timeouts, notifications, webhooks.
- Background execution: stations run in the request thread that triggered them; a slow model
  makes that request slow. The page keeps polling meanwhile.
- Automatic Andon on failed audit verification (ADR 0002) is not wired yet.

## Consequences
- The three roles can work from a phone today, on simulated lines, with the same guarantees
  as the Python API.
- The service is a thin layer: a bug in it can deny service or leak read access, but cannot
  approve a gate or release an Andon the engine would refuse.
- Live state is fragile until run persistence lands; the UI and docs say so.

## Amendments (2026-12-04, from the evaluation)
1. Repository layout (open question 3): the Control Room stays in `magister.server` behind the
   `magister[server]` extra, so one version ships the engine and its API. AGENTS.md now says so;
   a separate package would need a new ADR.
2. Hosted lines stay simulated-only until open question 1 is answered: the server refuses a run
   whose model adapter is not simulated (ADR 0008, section 6).
3. Agent tokens can read everything (see "Out of scope" and the threat model).
4. Publication gates: the gate page now shows, and the decision can bind, what the
   `write`/`external` steps after the gate will act on (ADR 0009, Proposed). Packs should also
   review a tool-made summary of what will be published (docs/packs.md).
5. The `simulated` flag ambiguity is resolved by ADR 0008 (Proposed).

## Open questions for the Architect
1. *Answered 2026-12-04 for paid runs*: starting a run with a real model needs role architect or
   manager (ADR 0007 amendment, implemented by [ADR 0010](0010-control-room-live-lines.md));
   simulated runs can still be started by any registered human or system.
2. Should reading be restricted per role or per line in a later version?
3. *Resolved 2026-12-04*: `magister.server`, not a separate `control_room/` package (see
   "Amendments").
