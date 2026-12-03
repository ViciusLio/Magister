# Control Room

The Control Room is a small web service where the three human roles work
([ADR 0006](adr/0006-control-room.md), status Proposed):

- **Validators** decide at gates: approve, reject with a note, or edit.
- **Managers** watch cost and status, and pull or release the Andon for one run or all runs.
- **Architects** see the installed lines (read only) and can do everything the other roles can.

It is one page with no build step and no external assets, works on a 380 px phone, follows the
system light/dark setting (with a switch) and speaks English and Italian (default from the
browser, switch in the header).

> **Limits of v0, read first.** Run state lives in the server's memory: **restarting the
> server loses the runs in progress**. Their audit chains are kept in SQLite and stay
> verifiable, and the page lists them as "interrupted". Run the server with a single worker.

## Run it

```bash
pip install -e ".[server]" -e packs/data     # the data pack registers the retail_sales line

# 1. A key for the audit chain's HMAC (at least 32 bytes, readable only by you)
python -c "import secrets; print(secrets.token_hex(32))" > audit.key && chmod 600 audit.key

# 2. One token per person. On a terminal this prints a new random token and its digest;
#    give the token to its owner, put only the digest in the config.
magister serve --hash-token
#    Or hash a token you already have, from standard input (never on the command line):
printf '%s' "$TOKEN" | magister serve --hash-token

# 3. Start (binds 127.0.0.1:8000)
magister serve --config server.yaml --db magister.db
```

Open <http://127.0.0.1:8000> and paste your token.

`server.yaml` (the digests below are of obviously fake example tokens; make your own):

```yaml
principals:
  - id: anna
    role: architect
    token_sha256: "<64 hex characters from magister serve --hash-token>"
  - id: vera
    role: validator
    token_sha256: "<...>"
  - id: hugo                 # a second validator: an edit must be approved by someone else
    role: validator
    token_sha256: "<...>"
  - id: marco
    role: manager
    token_sha256: "<...>"
  - id: nightly-ci           # optional: a system principal may start runs, never decide
    kind: system
    token_sha256: "<...>"
audit_key_file: audit.key    # or set MAGISTER_AUDIT_KEY (not both)
# Optional:
# workspace_dir: ./runs       # where tools write; default a new temporary folder
# lines: [retail_sales]       # only these installed lines
# public_origin: https://magister.example.org   # required with --allow-remote
# session_idle_minutes: 60
# session_max_hours: 12
# max_body_bytes: 262144
# auth_failure_limit: 10
# auth_failure_window_seconds: 300
```

Quote the digests: YAML would read a digest made only of digits as a number.

### On a phone

Keep the server on `127.0.0.1` and put a TLS-terminating reverse proxy in front of it (Caddy,
nginx, a tunnel with TLS). Then:

```bash
magister serve --config server.yaml --host 0.0.0.0 --allow-remote   # only behind the proxy
```

`--allow-remote` is refused unless the config sets `public_origin: https://...` (the address
the phone uses). Prefer binding `127.0.0.1` even then, with the proxy on the same machine.
The proxy must pass the original `Host` (or the server answers 400) and should set
`X-Forwarded-For`/`X-Forwarded-Proto`; uvicorn trusts them only from `127.0.0.1`.

## Lines

Lines come from installed packs through the entry point group `magister.lines`: a callable
returning a `magister.hosting.LineSpec` (name, title, description, line definition, whether
the model is simulated, and `build(workspace)` giving one run's handlers, model adapter and
initial data). The data pack registers:

```toml
[project.entry-points."magister.lines"]
retail_sales = "magister_data.hosted:retail_sales"
```

`retail_sales` uses the simulated model and synthetic data, so its runs are flagged
`simulated`. There are no scripted personas: you decide. The first rules proposal hides an
error (rule R5 drops negative amounts, which are refunds). The simulated agent revises the
rules only if your rejection note at `gate_rules` says the negative rows **are refunds**;
any other note makes the station fail, exactly as in `magister demo data`.

## Screens

| Screen | Who uses it | What it shows |
|---|---|---|
| Runs | everyone | status, cost against budget, Andon flag, waiting gate; start a run |
| Approvals | validators | the queue of gate requests; for each, the artifacts under review with their content, who produced them, the recorded SHA-256 and the SHA-256 the page computed itself; inspector verdicts and AI output nobody reviewed are labelled **AI-generated, advisory**; Approve, Reject (note required), Edit |
| Run detail | everyone | summary, cost per station and model, audit verification recomputed by the server, the timeline from the audit chain |
| Andon | managers, architects | stop one run or all, release (with extra budget after a budget stop), always behind a confirmation step with a reason |
| Lines | architects | the stations of each installed line, gates highlighted (read only) |

Buttons a role cannot use are hidden, but that is only a convenience: the server passes every
action to the engine, which decides.

### How a decision is bound to what you saw

The page receives each artifact as the exact canonical JSON text the engine hashed. It shows
that text (indented without being parsed, so numbers appear exactly as stored), computes its
SHA-256 in the browser and sends those hashes as `seen_sha256`. If the content changed in the
meantime, or the page and the server disagree, the engine refuses the decision. Hashing needs
a secure context (`https://` or `http://127.0.0.1`); elsewhere the buttons stay disabled.

An **edit** is sent as JSON text and parsed by the server. It becomes a new artifact that
returns to the same gate: the engine refuses an approval by the person who edited it, so a
second validator decides.

## API

JSON under `/api/v1`, OpenAPI at `/api/v1/openapi.json` (the Swagger UI is off: it loads
assets from a CDN). Errors always look like `{"error": {"code": "...", "message": "..."}}`.

```bash
B=http://127.0.0.1:8000/api/v1
H="Authorization: Bearer $TOKEN"
curl -s -H "$H" -X POST -H 'Content-Type: application/json' -d '{"line":"retail_sales"}' $B/runs
curl -s -H "$H" $B/gates
curl -s -H "$H" $B/runs/RUN_ID/gate          # content + content_sha256 per artifact
curl -s -H "$H" -X POST -H 'Content-Type: application/json' \
  -d '{"decision":"approve","note":"ok","seen_sha256":{"profile.report.v1":"<sha256 of content>"}}' \
  $B/runs/RUN_ID/gates/REQUEST_ID/decision
curl -s -H "$H" -X POST -H 'Content-Type: application/json' \
  -d '{"reason":"checking","confirm":true}' $B/runs/RUN_ID/andon
curl -s -H "$H" -X POST -H 'Content-Type: application/json' \
  -d '{"reason":"ok","confirm":true,"extra_budget_usd":0.05}' $B/runs/RUN_ID/andon/release
curl -s -H "$H" $B/runs/RUN_ID/audit/verify
```

Also: `GET /healthz` (public, says only `ok`) and `GET /metrics` (authenticated,
Prometheus text format, aggregate counts only: live runs by status, pending gates, global
Andon).

## Security model

**Authentication** is the server's job; **authorisation** is the engine's.

- Tokens are stored only as SHA-256 digests; a presented token is compared with every digest
  in constant time. Tokens are never logged, echoed, accepted in URLs or put in telemetry.
- The browser exchanges the token once for a session: an HTTP-only, `SameSite=Strict` cookie
  (`Secure` and `__Host-` prefixed over HTTPS) plus a CSRF token that must accompany every
  state-changing request. Scripts can send `Authorization: Bearer` instead.
- State-changing requests from another origin (`Origin`, `Sec-Fetch-Site`) are refused, and
  the `Host` header must be a loopback name or the configured public origin (DNS rebinding).
- Headers: a strict CSP with no inline script or style and `frame-ancestors 'none'`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `nosniff`; no CORS at all;
  `Cache-Control: no-store` on the API; HSTS with `--allow-remote`.
- Bodies are capped (256 KiB by default, chunked too); 10 failed authentications per client
  address in 5 minutes lead to 429.
- The page inserts every server value as text; a test fails if its code uses `innerHTML`,
  `outerHTML`, `insertAdjacentHTML`, `document.write` or `eval`, and a headless browser test
  renders hostile artifact content and notes.
- The engine gets the configured principals as its `directory` and signs every audit record
  with the HMAC key. Refused decisions and refused Andon actions are written into the run's
  audit chain by the engine (`gate.decision_denied`, `andon.denied`).
- Verification (`/audit/verify`) recomputes the chain from the database with the key; for live
  runs it also compares with the head held in memory, which catches truncation. Runs from an
  earlier process are verified without that anchor (the page says so).

### Limits (v0)

- Run state, the global Andon, sessions and rate-limit counters are in memory. A restart
  loses them; the audit chain stays.
- Every authenticated principal can read every run, gate and line. Any registered human or
  system principal can start a run (agents cannot). See the open questions in ADR 0006.
- No TLS in the server, no OIDC/SSO/MFA, no token rotation without restart.
- Behind a proxy, the auth-failure limit counts per address the proxy reports; with
  `X-Forwarded-For` missing, everyone shares one counter.
- Stations run in the thread of the request that triggered them; a slow real model makes that
  request slow.
- Installed packs are trusted code, like handlers (see
  [the threat model](security/threat-model.md)).
- Telemetry: one span per request with method, route template and status code only. Recent
  FastAPI versions add their own request spans, which include the URL path (run ids, never
  tokens or payloads).
