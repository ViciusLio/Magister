# ADR 0029 — Observer hooks: notify people when a gate waits for them

- Status: **Proposed** (2026-12-18). The Architect gave the direction on 2026-12-18 (observer
  hooks only; host configuration only; ids and links only; a signed webhook; asynchronous;
  every attempt audited; an SSRF guard; no model calls). Revision 2 (same day) folds in the
  supervisor's (Fable's) evaluation of hooks and of Kiro and Claude Code, and the
  orchestrator's changes: link only, no approval from a channel; deliveries audited in the
  control chain; pending gates notified again after a restart; off by default in `--demo`; a
  short beta event list; plain JSON and Slack-compatible text. The structure follows Fable's 14
  decisions. Second-model review pending. Not implemented.
- Date: 2026-12-18
- Depends on: ADR 0002 (gates, audit), ADR 0006 / 0010 (Control Room, server config),
  ADR 0013 (persistent run state, restore, the control chain), ADR 0019 (compatibility rules),
  ADR 0020 (demo mode), ADR 0021 (secrets provider), ADR 0022 (the store-wrapper pattern of
  `AnchoredAuditStore`)
- Fits with (in progress): ADR 0026 (run inputs, PR #68), ADR 0027 (evaluator), ADR 0028
  (lines without a pack, #70). None of them is touched: this ADR changes no `engine.py`,
  `line.py` or line YAML (decision 6).

## Context

A market review (2026-12-18) found that approval notifications (Slack, Teams, email) are table
stakes for tools of this kind. In Magister today a person learns that a gate waits for them only
by watching the Control Room. A gate that waits unseen costs hours. The usual fixes are watching
a screen, or a script that polls the API, and both are worse.

What the code does today (verified on `main` at `e0a0ae1`; the first four points were also
verified independently by the supervisor):

- There is no hook, webhook or notification code in `src/magister`.
- The engine writes 24 audit record types. Every record goes through one choke point,
  `AuditLog.append` (`audit.py:337`), which stores the record and only then moves the head.
  The ones that matter here are `gate.requested` (`engine.py:1785`), `andon.pulled` (`:2131`,
  `:2169`, global `:2213` and per run `:2221`), `run.halted` (`:2121`), and the closing
  `run.completed` / `run.ended` (`:2309`, `status` = `completed`, `rejected` or `failed`).
- OpenTelemetry counters already cover runs, gate decisions, the Andon and cost
  (`telemetry.py`). Metrics do not need hooks.
- The trust boundary for what runs and where data may go is the **server config**, never a line
  YAML and never the browser (ADR 0028, decision 1).
- Appends happen while the engine holds `run.lock` (`engine.py:1170-1176`), and from branch
  threads inside parallel groups (ADR 0016).
- A run's chain is **sealed** after `run.completed` / `run.ended` (`audit.py:179`, `:339`):
  nothing can be appended to it afterwards.
- Restore (ADR 0013) refuses a run whose chain has records after the saved head unless they are
  `NEUTRAL_TYPES` (`restore.py:62-64`, `:438-470`).
- The engine's **control chain** (`engine.py:936-952`; line `magister.control`, id
  `control-<uuid>`) holds events that concern no single run. **It already takes host records**:
  `demo.started`, written by the server (`server/demo.py:97`), and `engine.restored`
  (`restore.py:198`). It is skipped in run lists (`room.py:732`, `visual.py:138`, `:562`,
  `:585`, `:592`) and verifiable from the API (`room.py:969`).
- ADR 0022 added anchoring **without changing the engine**: `AnchoredAuditStore` wraps the
  `AuditStore` and acts after each stored record (`anchoring.py:470`).
- The server config has `public_origin` (`server/config.py:108`); run pages are `#/runs/<id>`
  (`static/app.js:997`). ADR 0021 secrets come from a `SecretsProvider` (`secrets.py:71`),
  built today only from the models config (`live/config.py:233`).
- `LineDef.name` is a free string written by the line's author (`line.py:249`); station and
  gate ids match `^[a-z][a-z0-9_]*$` (`line.py:171`); run ids are `run-<12 hex>`
  (`engine.py:1109`).

What has to stay true: no side effect without a human gate; an agent never decides; every model
call is bounded and counted; one tamper-evident record of what happened; the core knows no
domain; existing chains keep their exact bytes (ADR 0019).

### Why a notification is not an ungated side effect

The gate rule (AGENTS.md principle 1, enforced at load) covers **AI output reaching a write or
external step**. A notification payload has **no artifact-derived field**: every field comes
from the host config, the line definition's ids, or the engine (decision 4). So it carries no
AI output, and it is outside the rule by construction. That exception holds only while the
payload schema stays fixed in code. Two leaks remain, and the operator accepts both by
configuring a hook:

- **metadata**: that a run exists, its line, its gates, its timing;
- **one bit per event**: a model can, for example, make a station fail, and so choose whether
  a `run.failed` notification is sent.

Neither carries text a model wrote. If a later change lets any model-written text into a
payload, this exception ends and the change needs a gate or a new ADR.

## Predictions written before the design (to check when it is built)

1. **No run chain changes, with or without hooks.** With hooks configured, every golden chain
   and every `line_sha256` is identical byte for byte; the only new records are in the control
   chain (decision 8). *Exit rule:* if any run chain or golden test changes when hooks are
   configured, the attach point (decision 6) is wrong and goes back to review.
2. **`engine.py` is not touched.** *Exit rule:* if the implementation needs more than a
   docstring change in `engine.py`, stop and say why in this ADR before going on.
3. **A dead receiver costs a run nothing.** With a receiver that never answers, a scripted run
   with three gates reaches the same end status as with no hooks, and its wall time grows by
   less than 100 ms. The control chain shows `hook.failed` for every event. *Exit rule:* any
   difference in the run's outcome blocks the merge.
4. **Payloads hold no run content.** A test puts a marker string into every free-text field a
   run can hold: initial data, artifact payloads, a rejection note, a person's Andon reason, an
   end reason, and the line's `name` and `description`. It asserts the marker is in no request
   body sent to the test receiver, in either format.
5. **The control chain's growth stays acceptable** (decision 8). At 4 events per run and one
   hook, 1,000 runs a day add about 4,000 records a day to the control chain, which restore
   verifies in full at every start (`restore.py:217-246`). *Exit rule:* if verifying a control
   chain of 1.5 million records (a year at that rate) takes more than 10 s on the CI runner,
   delivery records move to a delivery chain of their own (decision 8, option c) before this
   leaves beta.
6. (Supervisor's predictions, kept.) The review will question decision 8 and decision 11 first.
   Someone will ask for "approve in Slack" within a week of shipping. The Slack text will be
   where someone tries to add the gate note or the artifact title.

## Decisions (each with options and a recommendation)

### 1. Scope of hooks

Options:

- **(a) Observers only**: react to an event after it is recorded; notify; never block, change,
  approve or delay anything in a run.
- **(b) Observers and check (blocking) hooks**, like Claude Code's and Kiro's pre-tool hooks.
- **(c) Observers and side-effect hooks**: a hook that acts on the world (opens a ticket,
  deploys, posts content).

**Recommendation: (a).** (b) is decision 14. (c) contradicts the first principle: a real effect
stays a station with a declared `side_effect`, behind a gate, bound to what was approved
(ADR 0009). A hook that writes or sends content would be an ungated side effect under another
name.

Invariants that follow (each tested): nothing a hook does or answers has a path back into the
engine; the engine reads no hook outcome; a hook is never needed for a run to go on.

### 2. Where hooks are configured

Options:

- **(a) Line YAML** (a `notify:` block), as Kiro (`.kiro/hooks`) and Claude Code (project
  settings) let a project define hooks.
- **(b) Server config only**, and Python for library users.
- **(c) Both.**

**Recommendation: (b).** A URL is an egress destination: choosing it is the operator's
decision, like principals and keys. With ADR 0028 any user who can hand the server a YAML file
is a line author; a line that could name a URL could send data out without the host's consent.
A line YAML with a `hooks`, `notify` or `webhooks` key is refused by the existing unknown-field
check (`extra="forbid"`, `line.py:246-247`), and a test keeps it so. Later, a line may name a
**channel** that the host maps to a hook, as model tiers map to models (ADR 0023); the line
would still choose no destination. That needs its own ADR.

Library users build the dispatcher in Python and pass the observed store to the engine
(decision 6).

### 3. Events

Options: **(a)** every record type; **(b)** a fixed short list in code, extended only by ADR.

**Recommendation: (b)**, with these beta events:

| Hook event | Audit record | Data added |
|---|---|---|
| `gate.requested` | `gate.requested` | `gate`, `request` |
| `andon.pulled` | `andon.pulled` | `scope` (`run`, `global`), `automatic` |
| `run.halted` | `run.halted` | (the run stopped because of an Andon) |
| `run.failed` | `run.ended` with `status` `failed` or `rejected` | `status` |
| `run.completed` | `run.completed` | |

A "stopped" run is `run.halted`: `RunStatus.STOPPED` is not terminal (`engine.py:62-68`). A run
a person rejected at a gate ends `rejected`; it goes out as `run.failed` with `status: rejected`,
so a beta host needs one subscription for "the run did not finish".

A global Andon writes one record in the control chain and one per live run (`engine.py:2213`,
`:2221`). The control chain's record is sent; the per-run copies are not, so a global stop is
one notification, not fifty.

Not hookable in the beta (each can be added by amending this ADR): `run.started`,
`gate.decided`, `andon.released`. Never hookable: refusals (`*.denied`: anyone with a token can
cause them, so a hook would let them flood a receiver); `llm.*`, `artifact.*` and `station.*`
(too close to content and too many); `hook.*` (a hook must not trigger itself).

### 4. Payload

Options: **(a)** a template the host writes; **(b)** a fixed schema in code: ids, the record
hash and a link.

**Recommendation: (b).** The schema is built field by field from the record by code, never by
copying `data`, and **the same fixed fields** feed both formats (decision 10). A host can choose
a format but cannot add a field. Plain JSON:

```json
{
  "schema": "magister.hook/1",
  "delivery": "hd_8f3c2a...",
  "event": "gate.requested",
  "time": "2026-12-18T10:42:07.123456+00:00",
  "run_id": "run-1a2b3c4d5e6f",
  "line": "vendor_due_diligence",
  "line_title": "Vendor due diligence",
  "gate": "gate_reviews",
  "request": "gr-77d1",
  "status": null,
  "scope": null,
  "automatic": null,
  "event_seq": 14,
  "event_hash": "5f0c...",
  "url": "https://magister.example.org/#/runs/run-1a2b3c4d5e6f",
  "simulated": false,
  "renotify": false
}
```

Field rules:

- `line` is the **host's line key** (the `magister.lines` entry point or the ADR 0028
  `line_files` key), not `LineDef.name`, which is the line author's free text. For library users
  without a key, `LineDef.name` is sent only if it matches `^[A-Za-z0-9._-]{1,64}$`, otherwise
  `null`. `line_title` comes from the host's registry (`hosting.py`), never from the line;
  `null` when there is none.
- `gate`, `request` and `run_id` match fixed patterns in code (`line.py:171`, `engine.py:1109`);
  a value that does not match is sent as `null` (a guard against a future change that loosens
  them).
- `event_seq` and `event_hash` tie the notification to one record. A receiver can check them
  against `GET /api/v1/runs/{id}/audit/verify`, and a forged notification names a hash that no
  chain has.
- `url` is `link_base` (default: the server's `public_origin`) + `/#/runs/<run id>`, or `null`
  when neither is set. For a global Andon it is the Andon page.
- `renotify` is `true` on a notification sent again after a restart (decision 11).
- **Never sent**: artifact content, ids or hashes of artifacts, initial data, model output,
  prompts, gate or edit notes, a person's Andon reason, a run's end reason, cost, principal
  ids, the line's `description`. Free text in a run can carry prompt-injected instructions; a
  notification must not carry them into Slack or a ticket. Principal ids are personal data: none
  is sent in this version (open item 1).
- An automatic Andon's reason is an engine code, but it is not sent either: one rule ("no
  reasons") is easier to keep than a list of safe ones.

### 5. Approval from the channel

Options: **(a)** approve or reject buttons in Slack or email; **(b)** a link to the Control Room
only.

**Recommendation: (b).** A decision taken in a chat channel would lose what a gate decision is
made of: the identity check of the ADR 0021 provider, separation of duties, and the
`content_sha256` of what the person saw (`engine.py:1785-1792`). The link opens the gate page,
which asks for sign-in; the link itself grants nothing. "Approve in Slack" stays no until
identity and the evidence of what was seen can be carried there, which is a separate design.

### 6. Ordering and the attach point

Options for **when**: **(a)** before the record is committed; **(b)** after it is committed,
asynchronously.

Options for **where in the code**: **(a)** calls at each event site in `engine.py` (about a
dozen places to keep in step, in the file four sessions are editing); **(b)** a new
`Engine(..., observers=...)` parameter; **(c)** a store wrapper,
`ObservedAuditStore(inner, dispatcher)`, the ADR 0022 pattern: it calls `inner.append(record)`
and, **only if that returned**, offers the record to the dispatcher.

**Recommendation: after commit, asynchronously, through (c).** It is the strongest form of
"after the record is written": a notification cannot exist for an event that is not stored. It
is the `AuditLog.append` choke point seen from below, so it covers the control chain and
restored runs too, and it needs no engine change. Under the engine's locks the wrapper only
looks the record type up in a frozenset and calls `queue.put_nowait`. Reading the run's first
record, building and signing the payload, and sending all happen on worker threads, outside
every engine lock.

Library users "register hooks on the Engine" by building it with the observed store:

```python
from magister.hooks import HookDispatcher, WebhookHook, observe

dispatcher = HookDispatcher(
    [WebhookHook(name="approvals", url="https://hooks.example.org/magister",
                 secret=secrets.get("MAGISTER_HOOK_APPROVALS"),
                 events={"gate.requested"}, format="json")],
    allowed_hosts={"hooks.example.org"},
    link_base="https://magister.example.org",
)
engine = Engine(handlers, audit_store=observe(store, dispatcher), audit_key=key)
dispatcher.bind(engine)      # where delivery records go (decision 8)
...
dispatcher.close(timeout=10) # drain on shutdown
```

With `AnchoredAuditStore` the observed store wraps outermost (`observe(anchored, ...)`), so a
notification follows the anchoring attempt; neither depends on the other. Option (b) can come
later as sugar over (c) without changing the mechanism.

### 7. Failure

Options: **(a)** fail or stop the run; **(b)** bounded retries, then a recorded and visible
failure, and the run goes on.

**Recommendation: (b).**

- One bounded queue and one worker thread per hook (`queue_size` default 1,000, max 10,000), so
  a slow receiver delays only its own notifications.
- Timeout per attempt: `timeout_seconds` default 5, max 30 (connect and read).
- Retries: `max_attempts` default 3, max 5; only after a timeout, a connection error, `429` or
  `5xx`; waits 1 s, then 4 s, then 16 s (capped at 30 s), with jitter. A `3xx`, another `4xx`,
  a TLS error or a refused address is final.
- Queue full: the event is dropped, counted in `hook.dropped` (decision 8), and the engine
  never waits.
- Order: per hook, events leave in the order they were stored; across hooks there is no order.
- Shutdown: `close(timeout)` stops accepting, drains until the deadline, then records
  `hook.failed` with `shutdown` for what is left. The server calls it on stop.
- **Visible**: besides the record, a warning log line and the metric, the Control Room shows
  "notification not delivered" on the run's page (and on the gate card) when the control chain
  has a `hook.failed` or `hook.dropped` for that run. The gate keeps waiting; the page says the
  person may not have been told.
- Guarantee: a queued event is in memory. A crash loses it, apart from pending gates, which
  decision 11 covers. A persistent outbox is the production gap.

### 8. Where deliveries are audited

The direction: record every attempt, keep run chains and restore exact, and write nothing new
when hooks are not configured.

Options:

- **(a) The run's own chain.** Not possible for the end events: the chain is sealed after
  `run.completed` / `run.ended` (`audit.py:339`). For the others, a record a worker thread writes
  between two state saves makes the run unrestorable (`restore.py:438-470`), unless `hook.*`
  joins `NEUTRAL_TYPES`. It would also make the run's chain depend on network timing and break
  golden chains.
- **(b) The engine's control chain.** Verified on `e0a0ae1`:
  - it already takes host records (`demo.started` from the server, `engine.restored` from
    restore);
  - restore uses only its global `andon.pulled` / `andon.released` records and ignores every
    other type (`restore.py:224-246`), so `hook.*` records change no restore decision;
  - it is signed with the audit key, never sealed, skipped in run lists, and verifiable from the
    API;
  - appends are serialized by its log's lock, so worker threads and the engine (global Andon,
    refusals) can share it;
  - it is created on first use, so a host with no hooks writes nothing new.

  The cost: it is reopened and continued across restarts (`restore.py:268-276`), and restore
  verifies every control chain in full at each start (`restore.py:217-246`). So hook records make
  it grow with traffic, and every start pays for that growth. Prediction 5 bounds it.
- **(c) A delivery chain of its own** (`hooks-<YYYYMMDD>-<uuid12>`, line `magister.hooks`,
  rolled per process start and per UTC day). Bounded size, and restore never reads it. But it
  adds a chain prefix that six places must learn to skip (room, visual, finops, restore, CLI
  listings).

**Recommendation: (b), the control chain**, as the orchestrator asked. It works, it is verified
above, and it adds no new kind of chain. The dispatcher writes through `engine.control_log()` at
every delivery and never caches the log: restore may replace it (`restore.py:254`, `:270`). If
prediction 5's exit rule trips, (c) is the fallback, and it changes only where the records are
written, not their content. Earlier drafts of this ADR recommended (c); it is kept here as that
fallback.

Records (actor `magister`, control chain only):

| Type | Fields |
|---|---|
| `hook.delivered` | `hook` (name), `delivery` (id), `run_id` (`null` for a global Andon), `event`, `event_seq`, `event_hash`, `attempts`, `outcomes` (one per attempt: HTTP status or error class), `elapsed_ms`, `renotify` |
| `hook.failed` | same fields; the last outcome says why: `timeout`, `connection`, `tls`, `refused_address`, `http_3xx`, `http_4xx` or `http_5xx` with the status, `shutdown` |
| `hook.dropped` | `hook`, `count`, and per run the first and last `event_seq`: events refused because the queue was full, coalesced per hook and per second |

"Every attempt is recorded" is met by `outcomes`, which lists each attempt in order inside the
record that closes the delivery. Error messages are not recorded, only classes, because a
receiver's error text is untrusted. If the control chain itself cannot be written (a full
disk), the dispatcher logs at error level, counts it in a metric, and does not touch any run.

### 9. Authentication of the sender

Options: **(a)** none; **(b)** an HMAC signature with a secret held by the provider, plus a
timestamp.

**Recommendation: (b), in the Standard Webhooks scheme** (an open specification, principle 6).
The headers are:

- `webhook-id`: the delivery id, the same on every retry, so a receiver can deduplicate;
- `webhook-timestamp`: Unix seconds;
- `webhook-signature`: `v1,<base64 HMAC-SHA256(secret, "<id>.<timestamp>.<body>")>`.

Receivers reject timestamps more than five minutes old; the docs say so, and the demo receiver
does it.

- The secret is named in the config (`secret: NAME`) and read from an ADR 0021 provider (the
  `hooks.secrets` block, default `env`). It is never a value in the config. If it is missing,
  blank or shorter than 32 bytes, the server refuses to start (fail closed, like the audit key,
  `config.py:223`), and the message names the hook, never the secret.
- Every hook is signed; there is no unsigned mode. In the Slack format, Slack ignores the
  headers; the secret then protects nothing on Slack's side, and the Slack webhook URL itself is
  the credential. So the URL is also read from the secrets provider (`url_secret: NAME`) when
  `format: slack`.

### 10. Destinations and formats

Options for destinations: **(a)** any URL; **(b)** HTTPS only, no redirects, timeouts, an
allow-list of hosts, private addresses refused.

**Recommendation: (b).**

- `allowed_hosts`: exact host names, no wildcards. A hook whose URL's host is not in the list
  stops the server at start. (Fable proposed the allow-list as optional; the Architect's
  direction makes it required, and it is kept required.)
- HTTPS only. `http` is accepted only with `allow_private_addresses: true`, which exists for
  local testing; the server then warns at every start.
- No redirects (a `3xx` is a failure), no cookies, no proxy taken from the environment, a body
  of at most 4 KiB, and a response body read up to 1 KiB and discarded.
- At every attempt the host is resolved, **every** resolved address is checked, and the
  connection goes to a checked address, keeping the name for TLS SNI and the `Host` header. So
  DNS rebinding between check and connect does not work. Unless `allow_private_addresses: true`,
  these are refused:
  - loopback and unspecified;
  - private: RFC 1918 and `fc00::/7`;
  - link-local, including `169.254.169.254`;
  - CGNAT `100.64.0.0/10`;
  - multicast and reserved ranges;
  - the IPv4-mapped IPv6 forms of all of these.

Options for formats: **(a)** plain JSON only; **(b)** plain JSON and Slack-compatible text;
**(c)** also email.

**Recommendation: (b).** `format: json` sends decision 4's object
(`Content-Type: application/json`). `format: slack` sends `{"text": ...}`, with the text built
by one function in code from the same fixed fields. For example:

> Magister: gate `gate_reviews` is waiting for a decision. Line: Vendor due diligence. Run
> `run-1a2b3c4d5e6f`. Open: <https://magister.example.org/#/runs/run-1a2b3c4d5e6f>

Every value inside the text is escaped for Slack (`&`, `<`, `>`), so no value can make a mention
or a link. There is no host-written template: the text is where content would creep in
(prediction 6). Teams reads the same `{"text": ...}` through its incoming webhooks. Email is
out: a webhook relay covers it without SMTP secrets in Magister.

### 11. Restart

Options: **(a)** what was queued is lost; **(b)** after restore, notify once more every gate
that is still pending, and record what was not delivered.

**Recommendation: (b).** After `engine.restore()`, the server calls
`dispatcher.renotify_pending(engine.runs())`. For each restored run with a pending gate it
reads the run's latest `gate.requested` record and queues it with `renotify: true`, once per
start. It appends nothing to the run's chain and changes no engine state. Restore itself already
writes `run.ended` for the runs it refuses; those go out as `run.failed` through the wrapper.

Other events that were queued at a crash are lost. Their absence can be found: an event in a run
chain without a delivery record in the control chain. The docs show the query, and a persistent
outbox is the production gap. Gates are notified again because a person who was never told is
the failure that matters; a lost `run.completed` costs nothing but a missed message.

### 12. Demo mode

Options: **(a)** demos send like any run; **(b)** nothing is sent from a demo server unless a
switch says so.

**Recommendation: (b).** With `magister serve --demo` (ADR 0020), hooks are off unless the
config sets `hooks.in_demo: true`; the start log says which. Outside demo mode, a run whose
`run.started` has `demo: true` still sends, with `simulated` set, so a receiver can drop it. The
"approval requested" walkthrough sets `in_demo: true` against the local receiver.

### 13. Model spend

Hooks never call a model; there is no alternative to weigh. `magister.hooks` imports nothing
from `llm`, `live` or `budget`, and an import test keeps it so. Nothing is added to the worst
case (ADR 0024).

### 14. A blocking (policy) hook later?

Options: **(a)** never; **(b)** defer, and state now the only shape it could take.

**Recommendation: (b).** No blocking hook in this version. Checks already have homes:

- before a station: a `tool` station;
- after an AI station: the ADR 0027 deterministic check;
- an extra organisational rule before a decision: another gate.

All of these are in the line, in its fingerprint, and in the run's chain. A blocking hook
configured outside the line would make a run's behaviour depend on something the line's hash
does not cover: the audit would say "line X, version Y" and not be the whole truth. If one is
ever needed, a later ADR may add a **host-level, deny-only** policy that can refuse or stop
(like the Andon) and can never approve, skip, edit or let something through. "A hook can only
make things stricter" is the rule now, so that it cannot be loosened by accident later.

## Configuration schema (server config)

```yaml
hooks:                              # optional; absent = no hooks, nothing new is written
  allowed_hosts: [hooks.example.org, hooks.slack.com]
  allow_private_addresses: false    # true only for local testing; warns at every start
  in_demo: false                    # decision 12
  link_base: null                   # default: public_origin
  secrets:                          # ADR 0021 provider for hook secrets; default: env
    provider: env                   # or: file, with dir: /run/secrets
  webhooks:
    - name: approvals               # 1-64 of a-z, 0-9, _ and -; unique
      url: https://hooks.example.org/magister
      secret: MAGISTER_HOOK_APPROVALS   # a NAME in the secrets provider, never a value
      format: json                  # json | slack
      events: [gate.requested, andon.pulled]   # required, from decision 3's list
      lines: [vendor_due_diligence] # optional filter by line key; default: all
      timeout_seconds: 5            # 1..30
      max_attempts: 3               # 1..5
      queue_size: 1000              # 1..10000
    - name: team_channel
      format: slack
      url_secret: MAGISTER_HOOK_SLACK_URL   # format slack: the URL is a secret too
      secret: MAGISTER_HOOK_SLACK_SIGNING
      events: [gate.requested, run.failed]
```

Pydantic with `extra="forbid"`; at most 20 webhooks. The server refuses to start, with a
message that names the hook and never the secret, when a hook has:

- an unknown event or a duplicate name;
- a host outside `allowed_hosts`;
- `url` and `url_secret` both set, or neither;
- a missing or short secret.

## Telemetry

- `magister.hooks.deliveries`: a counter with `hook`, `event` and `outcome` (`delivered`,
  `failed`, `dropped`).
- `magister.hooks.attempt_seconds`: a histogram with `hook`.
- `magister.hooks.queue_depth`: an observable gauge with `hook`.
- A span `magister.hook.deliver` for each delivery, on the worker thread. It is not a child of
  the run's span, because it outlives it.

All documented in `docs/observability.md`.

## Invariants kept (each with a test)

1. A hook cannot block, delay, change, approve or fail a run. The engine never reads a hook's
   outcome, and the wrapper's only work under engine locks is a non-blocking put
   (prediction 3).
2. No notification exists without a stored audit record, and none for a record whose append
   raised.
3. Run chains are identical with and without hooks (prediction 1), and `engine.py` is unchanged
   (prediction 2).
4. No run content leaves the system, in either format (prediction 4).
5. Only the host configures hooks; a line cannot (decision 2).
6. Every delivery has a record (`hook.delivered`, `hook.failed`, or counted in `hook.dropped`),
   except events in memory at a crash (decision 11).
7. No secret appears in config, logs, records or exceptions (ADR 0021 `Secret`).
8. No model call and no spend (decision 13).
9. No decision can be taken through a notification (decision 5).

## Comparison with Claude Code and Kiro hooks

The supervisor's check of 2026-12-18 was done from search summaries of each product's docs.
Reopen the pages before quoting them outside the project. Sources include
https://code.claude.com/docs/en/hooks, https://code.claude.com/docs/en/permission-modes,
https://kiro.dev/docs/hooks/ and https://kiro.dev/docs/hooks/types/.

| | Claude Code | Kiro | Magister (this ADR) |
|---|---|---|---|
| Triggers | lifecycle events: session start and end, prompt submit, pre and post tool use, stop, subagent stop, notification, compaction; with matchers | prompt submit, agent stop, subagent stop, file create, save or delete, session start, pre and post tool use (they differ by surface) | five recorded engine events (decision 3), filtered by event and line |
| Action | a shell command (newer versions also have HTTP and model-prompt types), JSON on stdin | a shell command or an agent prompt | an HTTPS POST of a fixed payload |
| Can block or change | yes: pre-tool exit code 2 blocks; hooks can rewrite the tool's input; with several hooks, deny wins, and exit 0 does not approve | pre-tool can block (CLI: exit code 2) | no (decisions 1, 14) |
| Calls a model | prompt hooks can | agent-prompt hooks do | never (decision 13) |
| Where configured | user, project (in the repository), local and enterprise-managed settings; managed settings override the rest | workspace files (`.kiro/hooks`) | the server config only (decision 2) |
| Record | transcript; OpenTelemetry events | not documented as an audit record | signed, hash-chained records in the control chain (decision 8) |

**What we copy:**

- a short, named list of events;
- "a hook can only make things stricter" (Claude Code: exit 0 does not approve, deny wins);
  here it is the rule for any future policy hook (decision 14);
- policy-level configuration that a project cannot override (Claude Code's managed settings;
  here the server config);
- timeouts and a documented payload schema.

**What we deliberately do not copy:**

- **Shell-command hooks** (both): arbitrary execution with the server's rights.
- **Hooks that rewrite inputs** (Claude Code's updated input): a change to a run that no gate saw.
- **Agent-prompt hooks** (Kiro): model spend outside the worst case, not deterministic, and
  outside every gate.
- **Hook configuration in the project or line file** (both): it would let a line author add
  behaviour and choose where data goes (decision 2).
- **Approval in a chat channel** (common in workflow tools): it loses identity and evidence
  (decision 5).

## Consequences

- People can be told within seconds that a gate waits for them, in the tool they already watch.
- A new outbound network path exists. It is off by default and configured by the host. It sends
  only to allow-listed hosts, it is signed, it carries no content, and every delivery is
  recorded.
- The control chain grows with notification traffic (prediction 5).
- The Control Room gains a "notification not delivered" mark.
- Receivers must verify signatures and timestamps to be safe; the demo receiver shows how.

## Where the code goes and order of work

- New `src/magister/hooks.py` (core, no new dependency: standard library `http.client`, `ssl`,
  `socket`, `ipaddress`, `queue`, `threading`). It holds the event mapping, the payload and Slack
  text builders, `WebhookHook`, `HookDispatcher` (queues, workers, retries, records,
  `renotify_pending`, `close`), `ObservedAuditStore` / `observe`, the address guard, and the
  signature.
- `server/config.py`: the `hooks` block. `server/app.py`: build the dispatcher, wrap the store,
  bind, re-notify after restore, close on shutdown. `server/room.py`: the "not delivered" mark.
- `engine.py`, `line.py`, `restore.py` and packs: no change.
- Demo: `examples/hooks/receiver.py`, a standard-library receiver on `127.0.0.1` that checks the
  signature and the timestamp and prints each notification. Plus `docs/hooks.md` and its Italian
  version, with the Control Room "approval requested" walkthrough.
- Tests:
  - unit: payload allow-list, Slack escaping, the signature against the Standard Webhooks test
    vector, the address guard for every refused range, retries and backoff with a fake clock, a
    full queue, shutdown, re-notify;
  - integration: a local receiver thread (`allow_private_addresses: true`);
  - the five predictions.

## Production gap (ADR 0019 rule 6)

- Delivery is in memory: a crash loses queued notifications other than pending gates
  (decision 11). Production needs a persistent outbox in the state store, with the same records.
- No per-person routing (who may approve this gate); no Teams-specific or email format.
- No proxy support, no wildcard hosts, no mTLS to receivers.
- Several server replicas would each send the events of the runs they host. That is correct with
  one engine per replica (today's model); a shared outbox will need a lease.
- The control chain's growth (prediction 5).

## Alternatives considered

- **A polling API only** (`GET /api/v1/gates?since=`). Rejected as the answer: it moves the work
  to every host. It may come anyway, as a read API.
- **OpenTelemetry as the notification path.** Telemetry is best-effort, sampled and unsigned; it
  stays for observability, not for telling a person to act.
- **Server-Sent Events from the Control Room.** Useful for an open page, not for a person who is
  not looking. It complements notifications; it does not replace them.
- **CloudEvents as the body.** An open standard, considered in revision 1. Plain JSON with a
  `schema` field is simpler for the Slack-style receivers the beta targets. The fields map
  one-to-one if a host asks for it later.

## Open items for the Architect

1. **Approver identity.** `gate.decided` is not hookable in the beta. When it is, should it name
  the approver? Recommendation: no principal ids (personal data) until a host flag is decided.
2. **The control chain versus a delivery chain** (decision 8). Recommendation: the control
  chain, with prediction 5 as the exit rule.
3. **The Slack URL as a secret** (decision 9). Recommendation: yes.
4. **`run.failed` covering `rejected`** (decision 3). Recommendation: yes, with `status` saying
  which.
5. **Order of work.** Recommendation: one PR covering the webhook, both formats, the config, the
  records, the SSRF guard, re-notify, the "not delivered" mark, the demo receiver and the docs.

## Review

Second-model review pending (requested by the orchestrator). Revision 2 folds in the
supervisor's evaluation (shared notes, `kiro-claude-code-comparison-and-hooks-2026-12-18.md`).
Revision 1's record placement (a delivery chain) is now the fallback in decision 8.
