# ADR 0029 — Observer hooks: notify people when a gate waits for them

- Status: **Proposed** (2026-12-18). The Architect gave the direction on 2026-12-18 (observer
  hooks only; host configuration only; ids and links only; a signed webhook; asynchronous;
  every attempt audited; an SSRF guard; no model calls). This ADR writes it down with the
  options, and adds what the code showed (decisions 2 and 6). Second-model review pending.
  Not implemented.
- Date: 2026-12-18
- Depends on: ADR 0002 (gates, audit), ADR 0006 / 0010 (Control Room, server config),
  ADR 0013 (persistent run state and restore), ADR 0019 (compatibility rules), ADR 0021
  (secrets provider), ADR 0022 (the store wrapper pattern of `AnchoredAuditStore`)
- Fits with (in progress): ADR 0026 (run inputs, PR #68), ADR 0027 (evaluator), ADR 0028
  (lines without a pack). None of them is touched: this ADR changes no `engine.py`, `line.py`
  or line YAML (decision 2).

## Context

A market review (2026-12-18) found that approval notifications (Slack, Teams, email) are table
stakes for tools of this kind. In Magister today a person learns that a gate waits for them only
by watching the Control Room. A gate that waits unseen costs hours; the cure people reach for
(watching a screen, or a script that polls the API) is worse.

What the code does today (verified on `main` at `e0a0ae1`):

- Every engine event that matters here is an audit record, written through
  `AuditLog.append` (`audit.py:337`), which stores the record and only then advances the head.
  The types are `run.started` (`engine.py:1144`), `gate.requested` (`:1785`), `gate.decided`
  (`:1935`), `andon.pulled` (`:2131`, `:2169`, global `:2213` and `:2221`), `andon.released`
  (`:2197`, global `:2242`, `:2249`), and the closing `run.completed` / `run.ended`
  (`:2309`, with `status` = `completed`, `rejected` or `failed`).
- Appends happen while the engine holds `run.lock` (`engine.py:1170-1176`), and inside
  parallel branches from branch threads (ADR 0016).
- A run's chain is **sealed** after `run.completed` / `run.ended` (`audit.py:179`, `:339`):
  nothing can be appended to it afterwards.
- Restore (ADR 0013) refuses a run whose chain has records after the saved head unless they are
  `NEUTRAL_TYPES` (`restore.py:62-64`, `:438-470`). Saving happens at resting points, so any
  record a background thread adds to a run's chain between two saves would make that run
  unrestorable.
- The Global Andon and its refusals go to the engine's own **control chain**
  (`engine.py:936-952`), line `magister.control`, id `control-<uuid>`, skipped in run lists
  (`room.py:732`).
- ADR 0022 hooked anchoring in **without changing the engine**: `AnchoredAuditStore` wraps the
  `AuditStore` and acts after each stored record (`anchoring.py:470`).
- The server config has `public_origin` (`server/config.py:108`), the origin people use to
  reach the Control Room; run pages are `#/runs/<id>` (`static/app.js:997`). Secrets come
  from an ADR 0021 `SecretsProvider` (`secrets.py:71`), today built only from the models config
  (`live/config.py:233`).
- The core depends on pydantic, pyyaml and opentelemetry-api only. The standard library has
  everything an HTTPS POST needs.

What has to stay true: no side effect without a human gate; an agent never decides; every model
call is bounded and counted; one tamper-evident record of what happened; the core knows no
domain; existing chains keep their exact bytes (ADR 0019).

A notification **is** a side effect: data leaves the system. It is allowed without a gate only
because of what it may carry (ids and a link, decision 5), who may configure it (the host,
decision 3), and what it can do to a run (nothing, decision 1). Those three limits are the
reason this ADR exists; loosening any of them needs a new ADR.

## Predictions written before the design (to check when it is built)

1. **No run chain changes, with or without hooks.** With hooks configured, every golden chain
   and every `line_sha256` is identical byte for byte; the only new records are in delivery
   chains (decision 6). *Exit rule:* if any run chain or golden test changes when hooks are
   configured, the design is wrong where it hooks in (decision 2) and goes back to review.
2. **`engine.py` is not touched.** *Exit rule:* if the implementation needs more than a
   docstring change in `engine.py`, stop and say why in this ADR before going on.
3. **A dead receiver costs a run nothing.** With a receiver that never answers, a scripted run
   with three gates reaches the same end status in the same wall time (within 100 ms) as with
   no hooks, and the delivery chain shows `hook.failed` for every event. *Exit rule:* any
   difference in the run's outcome blocks the merge.
4. **Payloads hold no run content.** A test injects a marker string into every free-text field
   a run can hold (initial data, artifact payloads, a rejection note, a manager's Andon reason,
   an end reason) and asserts the marker is in no request body sent to the test receiver.

## Decisions (each with options and a recommendation)

### 1. What a hook may do: observe only

Options:

- **(a) Observer hooks.** React to an event after it is recorded; notify; never block, change,
  approve or delay anything in the run.
- **(b) Check (blocking) hooks**, like Claude Code's `PreToolUse`: a hook that can veto a step.
- **(c) Side-effect hooks**: a hook that acts on the world (opens a ticket, deploys).

**Recommendation: (a) only, in this version.** (b) is covered by stations: ADR 0027's
deterministic evaluator and `tool` stations already check work, inside the line, recorded in
the run's chain, and counted in its worst case. A check that lives in host configuration would
be invisible in the line and its fingerprint. (c) contradicts the first principle: a real
effect stays a station behind a gate, where it is bound to what was approved (ADR 0009).

Consequences that are invariants (tested, section "Invariants"): a hook's failure, slowness or
answer has no path back into the engine; no hook outcome is ever read by the engine; hooks run
no model and spend nothing.

### 2. Where hooks attach: an audit-store wrapper, not calls in the engine

Options:

- **(a) Calls in `engine.py`** at each event site (about a dozen, see Context): a dozen
  places to keep in step with every new event, in the file that four sessions are editing now.
- **(b) A new `Engine(..., observers=...)` parameter**, called from `AuditLog.append` or from a
  small engine helper. One choke point, but still an engine change and a new engine API.
- **(c) A store wrapper, `ObservedAuditStore(inner, dispatcher)`**, the ADR 0022 pattern. It
  calls `inner.append(record)` and, **only if that returned**, offers the record to the
  dispatcher with a non-blocking put. The engine needs no change: the host passes the wrapper as
  `Engine(audit_store=...)`, exactly as it would pass an `AnchoredAuditStore`.

**Recommendation: (c).** It gives the strongest form of "after the audit record is written":
a notification cannot exist for an event that is not stored. It sees every chain, including
the control chain (Global Andon) and restored runs (restore writes through the same store). It
works for library users unchanged: "registering hooks on the Engine" means building the engine
with the observed store:

```python
from magister.hooks import HookDispatcher, WebhookHook, observe

dispatcher = HookDispatcher(
    [WebhookHook(name="approvals", url="https://hooks.example.org/magister",
                 secret=secrets.get("MAGISTER_HOOK_APPROVALS"), events={"gate.requested"})],
    audit_store=store, audit_key=key, allowed_hosts={"hooks.example.org"},
    link_base="https://magister.example.org",
)
engine = Engine(handlers, audit_store=observe(store, dispatcher), audit_key=key)
...
dispatcher.close(timeout=10)   # drain on shutdown
```

What the wrapper does under the engine's locks is bounded: filter by record type (a frozenset
lookup), build nothing, `queue.put_nowait`. Building the payload, reading the run's first record
for its line, signing and sending all happen on the dispatcher's worker threads, outside every
engine lock.

Order with `AnchoredAuditStore`: the observed store wraps outermost (`observe(anchored, ...)`),
so a notification follows the anchoring attempt. Neither depends on the other.

Not chosen, (b), can be added later as sugar over (c) if library users ask for it; it would not
change the mechanism.

### 3. Who configures hooks: the host only

Options:

- **(a) Host configuration only**: the server config (`magister serve`), or Python for library
  users.
- **(b) Also in a line's YAML** (a `notify:` block), as Kiro and Claude Code allow hooks in a
  project's files.

**Recommendation: (a).** A line is authored by whoever writes the YAML; with ADR 0028 that is
any user who can hand the server a file. A line that could name a URL could send data out of
the system without the host's consent. The host owns where data may go; a line never gains
that power. A line YAML with a `hooks`, `notify` or `webhooks` key is refused by the existing
unknown-field check (`extra="forbid"`), and a test keeps it so.

### 4. Which events

Hookable events, mapped from audit records (nothing else is hookable; `hook.*` records never
are, so a hook cannot trigger itself):

| Hook event | Audit record | Notes |
|---|---|---|
| `run.started` | `run.started` | not for control or delivery chains |
| `gate.requested` | `gate.requested` | the one most hosts want |
| `gate.decided` | `gate.decided` | with `decision` (`approve`, `reject`, `edit`) |
| `andon.pulled` | `andon.pulled` | `scope` `run` or `global`; `automatic` |
| `andon.released` | `andon.released` | `scope` `run` or `global` |
| `run.completed` | `run.completed` | |
| `run.rejected` | `run.ended`, `status: rejected` | a person ended the run at a gate |
| `run.failed` | `run.ended`, `status: failed` | |

"Stopped" in the Architect's list is the Andon: a stopped run is not ended
(`RunStatus.STOPPED` is not terminal, `engine.py:62-68`), so it is `andon.pulled`. A global
Andon writes one record in the control chain and one per live run; the hook sends the control
chain's record, and the per-run ones only to hooks that subscribe to `andon.pulled` with
`per_run: true` (default false), so a global stop is one notification, not fifty.

Refusals (`gate.decision_denied`, `andon.denied`, `run.start_denied`) are not hookable in this
version: they are coalesced, can be triggered by anyone with a token, and would make the hook a
way to flood a receiver. A later ADR can add them with a rate limit.

### 5. The payload: ids and a link, never content

**Recommendation: a fixed allow-list of fields, built from the record's `data` by code, never
by copying `data`.** The body is a CloudEvents 1.0 event in structured JSON mode (an open
standard, principle 6; it costs nothing beyond the field names):

```json
{
  "specversion": "1.0",
  "id": "hd_8f3c...",
  "source": "magister://magister.example.org",
  "type": "magister.gate.requested",
  "time": "2026-12-18T10:42:07.123456+00:00",
  "datacontenttype": "application/json",
  "data": {
    "run_id": "run-1a2b3c",
    "line": "vendor_due_diligence",
    "line_title": "Vendor due diligence",
    "event": "gate.requested",
    "event_seq": 14,
    "event_hash": "5f0c...",
    "gate": "gate_reviews",
    "request": "gr-77d1",
    "station": null,
    "decision": null,
    "status": "awaiting_gate",
    "scope": null,
    "automatic": null,
    "url": "https://magister.example.org/#/runs/run-1a2b3c",
    "simulated": false
  }
}
```

Field rules:

- `line` from the run's `run.started` record; `line_title` from the host's line registry
  (`hosting.py`, host-written, never from the line), null for library users who give none.
- `event_seq` and `event_hash` tie the notification to one record: a receiver can check it
  against `GET /api/v1/runs/{id}/audit/verify`, and a forged notification names a hash no chain
  has.
- `url` is `link_base` (default: the server's `public_origin`) + `/#/runs/<run id>`; null when
  neither is set. The link grants nothing: the page needs the reader's own login.
- `decision` only on `gate.decided`; `scope` and `automatic` only on Andon events.
- **Never sent:** artifact ids' content, payloads or hashes of payloads, initial data, model
  output, prompts, rejection or edit notes, a person's Andon reason, a run's end reason, cost,
  principal ids. Free text in a run can carry prompt-injected instructions; a notification must
  not carry them into Slack or a ticketing system. Principal ids are personal data; whether a
  notification may name the approver is an open item (item 1).
- `simulated` mirrors the record flag, so a receiver can drop rehearsals.

### 6. Where delivery is recorded: a delivery chain, not the run's chain

The Architect asked that every attempt be recorded and that nothing change when hooks are not
configured. The code adds a constraint: a run's chain cannot take these records.

Options:

- **(a) The run's own chain.** Impossible for the events that matter at the end: the chain is
  sealed after `run.completed` / `run.ended` (`audit.py:339`). For the others, a record written
  by a worker thread between two state saves makes the run unrestorable (`restore.py:438-470`)
  unless `hook.*` joins `NEUTRAL_TYPES`, and the run's chain would become non-deterministic (a
  delivery record interleaves with the engine's records by network timing), breaking golden
  chains for any run with hooks.
- **(b) The engine's control chain.** Already signed and skipped in run lists, but restore reads
  all of it at every start (`restore.py:217`), and one record per event per hook would make it
  grow with traffic.
- **(c) A delivery chain of its own**: `hooks-<YYYYMMDD>-<uuid12>`, `run.started` with
  `line: magister.hooks`, `hooks: true`, then one record per delivery; never sealed; signed with
  the audit key; a new chain per process start and per UTC day, so no chain grows without bound.

**Recommendation: (c).** Run chains never change, with or without hooks (prediction 1); the
delivery chain is created on the first delivery, so a host without hooks writes nothing new
(ADR 0019). The room, `finops` and restore skip `hooks-` chains as they skip `control-`
(`room.py:732`, `restore.py:217`); `magister audit verify` verifies them like any chain.

Records (actor `magister`; in the delivery chain only):

| Type | Fields |
|---|---|
| `hook.delivered` | `hook` (name), `delivery` (id), `run_id`, `event`, `event_seq`, `event_hash`, `attempts`, `outcomes` (one per attempt: HTTP status or error class), `elapsed_ms` |
| `hook.failed` | same fields; the last outcome says why (`timeout`, `connection`, `tls`, `refused_address`, `http_4xx` with the status, `http_5xx` with the status, `shutdown`) |
| `hook.dropped` | `hook`, `count`, `first_event_seq` / `last_event_seq` per run: events refused because the queue was full, coalesced per hook and second |

"Every attempt is recorded" is met by `outcomes`: one entry per attempt, in order, in the record
that closes the delivery. A failure is never silent (a record, a log line at warning level, and
a metric) and never fails the run (decision 1). Error messages are not recorded, only classes:
a receiver's error text is untrusted.

If the delivery chain itself cannot be written (a full disk), the dispatcher logs at error level
and counts it in a metric; it does not retry the write and does not touch any run.

### 7. Delivery: a signed HTTPS webhook

Options for the first transport: **(a) a generic webhook**; (b) Slack first; (c) email first.

**Recommendation: (a).** One transport, one payload, and every chat or mail tool can take a
webhook through its own incoming-webhook feature or a small relay. Slack, Teams and email are
later **adapters** over the same payload (they reformat the fixed fields into a message; they
add no field), only if cheap and only in the same delivery path (same queue, SSRF guard and
records).

Request:

- `POST`, `Content-Type: application/cloudevents+json`, body as decision 5, at most 4 KiB.
- **Signature: the Standard Webhooks scheme** (an open specification, implemented by many
  receivers): headers `webhook-id` (the delivery id, the same on every retry, so a receiver
  can deduplicate), `webhook-timestamp` (Unix seconds), `webhook-signature: v1,<base64
  HMAC-SHA256(secret, "<id>.<timestamp>.<body>")>`. Receivers reject timestamps older than five
  minutes (documented, and the demo receiver does).
- The secret comes from the ADR 0021 secrets provider, by name (`secret: NAME`), never as a
  value in the config. A hook whose secret is missing, blank or shorter than 32 bytes stops the
  server at start (fail closed, like the audit key, `config.py:223`). Every hook is signed;
  there is no unsigned mode.
- `User-Agent: magister-hooks/<version>`. No cookies, no auth headers other than the
  signature, no redirects followed (a 3xx is a failure, `http_3xx`), the response body is read
  up to 1 KiB and discarded.

### 8. Execution: asynchronous, bounded, retried a little

- **One bounded queue and one worker thread per hook** (default `queue_size: 1000`, max
  10,000), so a slow receiver delays only its own notifications. Daemon threads, started with
  the dispatcher.
- **Timeout** per attempt: `timeout_seconds` default 5, max 30 (connect and read).
- **Retry**: `max_attempts` default 3, max 5; only after a timeout, a connection error, `429`
  or `5xx`; waits 1 s, then 4 s, then 16 s (capped at 30 s), with jitter. A `4xx` other than
  `429`, a TLS error or a refused address is final.
- **Queue full**: the event is dropped and counted in `hook.dropped` (decision 6). The engine
  never waits.
- **Order**: per hook, events leave in the order they were stored; across hooks there is no
  order. Receivers order by `time` and `event_seq`.
- **Shutdown**: `close(timeout)` stops accepting, drains until the deadline, then records
  `hook.failed` with `shutdown` for what is left. The server calls it on stop.
- **Delivery guarantee: at most once per attempt, at least zero.** Queued events live in
  memory: a crash loses them, and the delivery chain shows which events have no delivery record
  (a receiver or an operator can reconcile against the run's chain). A persistent outbox is the
  production gap (section "Production gap").

### 9. SSRF guard

The host names destinations; the guard makes sure a configured URL cannot be turned into a way
into the host's own network.

- `allowed_hosts`: a list of exact host names (no wildcards in this version). A hook whose URL's
  host is not in it stops the server at start.
- `https` only. `http` is accepted only together with `allow_private_addresses: true` (local
  testing), and the start log then warns at every start.
- At every attempt the host name is resolved, **every** resolved address is checked, and the
  connection is made to a checked address (the name is kept for TLS SNI and the `Host` header),
  so DNS rebinding between check and connect does not work. Refused unless
  `allow_private_addresses: true`: loopback, private (RFC 1918, `fc00::/7`), link-local
  (including `169.254.169.254`), CGNAT `100.64.0.0/10`, multicast, unspecified, reserved, and
  IPv4-mapped IPv6 forms of these. A refused address is a final `refused_address` failure.
- No proxy environment variables are read (`HTTPS_PROXY` would move the connection elsewhere);
  a configured `proxy:` is a later addition if a host needs one.

### 10. Configuration schema (server config)

```yaml
hooks:                              # optional; absent = no hooks, nothing new is written
  allowed_hosts: [hooks.example.org]
  allow_private_addresses: false    # true only for local testing; warns at start
  link_base: null                   # default: public_origin
  secrets:                          # ADR 0021 provider for hook secrets; default: env
    provider: env                   # or: file, with dir: /run/secrets
  webhooks:
    - name: approvals               # 1-64 of a-z, 0-9, _ and -; unique
      url: https://hooks.example.org/magister
      secret: MAGISTER_HOOK_APPROVALS   # a NAME in the secrets provider, never a value
      events: [gate.requested, andon.pulled]   # required, from decision 4's list
      lines: [vendor_due_diligence]  # optional filter by line key; default: all
      per_run: false                 # global Andon: also one notification per live run
      timeout_seconds: 5             # 1..30
      max_attempts: 3                # 1..5
      queue_size: 1000               # 1..10000
```

Pydantic with `extra="forbid"`; at most 20 webhooks. Unknown events, a duplicate name, a host
outside `allowed_hosts`, a missing secret or a short one: the server refuses to start, and the
message names the hook, never the secret.

### 11. Telemetry

`magister.hooks.deliveries` (counter; `hook`, `event`, `outcome` = delivered, failed, dropped),
`magister.hooks.attempt_seconds` (histogram; `hook`), `magister.hooks.queue_depth` (observable
gauge; `hook`). A span `magister.hook.deliver` per delivery, on the worker thread, not a child
of the run's span (it outlives it). Documented in `docs/observability.md`.

### 12. Where the code goes and order of work

- New `src/magister/hooks.py` (core: no new dependency; standard library `http.client`,
  `ssl`, `socket`, `ipaddress`, `queue`, `threading`): `HookEvent` mapping, payload builder,
  `WebhookHook`, `HookDispatcher`, `ObservedAuditStore` / `observe`, the address guard and the
  signature.
- `server/config.py`: the `hooks` block; `server/app.py`: build the dispatcher, wrap the store,
  close on shutdown.
- `room.py`, `finops.py`, `restore.py`: skip `hooks-` chains where `control-` chains are
  skipped (a one-line predicate each).
- `engine.py`, `line.py`, packs: no change.
- Demo: `examples/hooks/receiver.py`, a standard-library receiver on `127.0.0.1` that checks
  the signature and the timestamp and prints each notification; `docs/hooks.md` (EN) and its
  Italian version, with the Control Room "approval requested" walkthrough.
- Tests: unit (payload allow-list, signature against the Standard Webhooks test vector, address
  guard with every refused range, retries and backoff with a fake clock, queue full, shutdown),
  integration with a local receiver thread (`allow_private_addresses: true`), and the four
  predictions.

## Invariants kept (each with a test)

1. A hook cannot block, delay, change, approve or fail a run: the engine never reads a hook's
   outcome, and the wrapper's only work under engine locks is a non-blocking put
   (prediction 3).
2. No notification without a stored audit record; no notification for a record whose append
   raised.
3. Run chains are identical with and without hooks (prediction 1); `engine.py` unchanged
   (prediction 2).
4. No run content leaves the system (prediction 4).
5. Only the host configures hooks; a line cannot (decision 3).
6. Every delivery has a record (`hook.delivered`, `hook.failed`, or counted in `hook.dropped`),
   except events in memory at a crash (decision 8, production gap).
7. No secret in config, logs, records or exceptions (ADR 0021 `Secret`).
8. No model call, no spend: `hooks.py` imports nothing from `llm`, `live` or `budget`
   (an import test).

## Comparison with Claude Code and Kiro hooks

Both products have hooks; both are written for a developer's own machine and their own
project. What follows is how each documents its hooks at the time of writing (to verify again
before this ADR is accepted; a Fable evaluation of both runs in parallel and its findings will
be folded in).

| | Claude Code | Kiro | Magister (this ADR) |
|---|---|---|---|
| Triggers | lifecycle events (session start/end, prompt submit, before/after a tool, stop, notification, compaction), with matchers on tool names | IDE and agent events (file saved, created or deleted; prompt submit; agent stop; before/after a tool; manual) | recorded engine events only (decision 4), filtered by event and line |
| Action | a shell command (also HTTP and model-prompt types in newer versions), JSON on stdin | an agent prompt (the agent runs with the hook's instructions) or a shell command | an HTTPS POST of a fixed payload, nothing else |
| Can block or change | yes: a pre-tool hook can deny, ask or change the tool's input; a stop hook can make the agent continue | agent hooks act with the agent's powers | no (decision 1) |
| Calls a model | prompt hooks can | agent hooks do | never (invariant 8) |
| Where configured | user, project (in the repository), local and enterprise-managed settings | workspace files (`.kiro/hooks`) | the host only (decision 3) |
| Failure | a hook error is shown; a timeout ends the hook | | recorded, retried a little, never fails the run (decisions 6, 8) |
| Record | transcript and logs | | a signed, hash-chained delivery chain (decision 6) |

**What we copy:** named lifecycle events with a filter (Claude Code's matchers, here events and
lines); a structured JSON payload with a fixed schema; per-hook timeouts; the
enterprise-managed idea that the operator, not the project, decides what runs (Claude Code's
managed settings are the closest to our "host only").

**What we deliberately do not copy:**

- **Blocking and input-changing hooks.** In Magister the human gate is the only thing that
  decides; a check belongs in the line as a station (ADR 0027), where it is visible, recorded
  and budgeted.
- **Hooks defined in the project's files.** Repository-defined hooks are a known way for a
  checked-out project to run code or send data on the user's machine. Our line YAML is the
  equivalent of a project file (ADR 0028): it gets no hooks.
- **Shell commands and agent prompts as actions.** A shell command is arbitrary execution with
  the server's rights; an agent prompt is a model call, with spend and an injection surface,
  outside every gate. A webhook gives the receiver the event and nothing else.
- **Rich payloads** (transcripts, tool inputs, prompts). Ours carries ids and a link
  (decision 5).

## Consequences

- People can be told within seconds that a gate waits for them, in the tool they already watch,
  without the Control Room open.
- A new outbound network path exists. It is off by default, host-configured, allow-listed,
  signed, content-free and recorded.
- The Control Room run list, finops and restore learn one more chain prefix to skip.
- A receiver must verify signatures and timestamps to be safe; the demo receiver shows how, and
  the docs say so.

## Production gap (ADR 0019 rule 6)

- Delivery is in memory: a crash loses queued notifications (decision 8). Production needs a
  persistent outbox (in the state store, with the same records) and redelivery at start.
- No per-person routing (who is the eligible approver of this gate) and no Slack, Teams or email
  adapters yet.
- No proxy support, no wildcard hosts, no mTLS to receivers.
- Several server replicas would each deliver the events of the runs they host; with one engine
  per replica (today's model) that is correct, but a shared outbox will need a lease.

## Alternatives considered

- **Polling API only** (a `GET /api/v1/gates?since=` for a script to poll). Rejected as the
  answer to the request: it moves the work to every host and adds load; it may come anyway as a
  read API.
- **OpenTelemetry events as the notification path** (hosts route spans or logs to an alerting
  tool). Telemetry is best-effort, sampled and not signed; it stays for observability, not for
  telling a person to act.
- **Server-Sent Events from the Control Room.** Useful for an open page, not for a person who
  is not looking; complementary, not a replacement.

## Open items for the Architect

1. **Approver identity in `gate.decided`.** Recommendation: no principal id in this version
   (personal data leaves the system); a host flag `include_actor: true` can come later.
2. **`per_run` for the global Andon.** Recommendation: default false (one notification).
3. **Refusals as hookable events.** Recommendation: not in this version (decision 4).
4. **Standard Webhooks and CloudEvents** as the formats. Recommendation: yes; both are open and
   cost only field names. The alternative is a Magister-specific header and body.
5. **Order of work.** Recommendation: webhook, server config, delivery chain, SSRF guard, demo
   receiver and docs in one PR; adapters (Slack first, as a formatter) in a later PR only if the
   market review's users ask for it.

## Review

Second-model review pending (requested by the orchestrator).
