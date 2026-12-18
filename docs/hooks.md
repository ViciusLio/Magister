# Notifications: observer hooks

[Italiano](hooks.it.md)

Magister can tell people that a gate waits for them, in the tool they already watch (a chat
channel, a ticketing system, a relay that sends email). It sends a signed webhook when an event
is recorded. Design and decisions: [ADR 0029](adr/0029-observer-hooks.md).

A hook **only observes**. It cannot approve, reject, block, delay or change a run, and it never
calls a model. A run never waits for a hook, and a failed delivery never fails a run.

## What a notification carries, and what it never carries

A notification carries ids and a link only:

```json
{
  "schema": "magister.hook/1",
  "delivery": "hd_8f3c2a…",
  "event": "gate.requested",
  "time": "2026-12-18T10:42:07.123456+00:00",
  "run_id": "vendor_due_diligence-1a2b3c4d5e6f",
  "chain": "vendor_due_diligence-1a2b3c4d5e6f",
  "line": "vendor_due_diligence",
  "line_title": "Vendor due diligence",
  "gate": "gate_reviews",
  "request": "vendor_due_diligence-1a2b3c4d5e6f:gate:2",
  "status": null, "scope": null, "automatic": null,
  "event_seq": 14,
  "event_hash": "5f0c…",
  "url": "https://magister.example.org/#/runs/vendor_due_diligence-1a2b3c4d5e6f",
  "simulated": false,
  "renotify": false
}
```

It **never** carries artifact content, model output, prompts, initial data, gate or edit
notes, an Andon reason, a run's end reason, cost or the names of people. Run text can hold
prompt-injected instructions; a notification must not carry them into a chat. The schema is
fixed in code: a host chooses a format, never a field.

The link opens the Control Room, which asks for sign-in. There is no "approve" button in a
notification, by design: a decision needs the checked identity and the record of what the
person saw, which only the gate page has.

What does leave: that a run exists, its line, its gates and their timing. You accept that by
configuring a hook.

## Events

| Event | When |
|---|---|
| `gate.requested` | a gate waits for a decision |
| `andon.pulled` | an Andon was pulled on a run, or on every run (one notification for a global stop) |
| `run.halted` | a run stopped because of its own Andon |
| `run.failed` | a run ended without completing (`status`: `failed` or `rejected`) |
| `run.completed` | a run completed |

## Configuration (server config)

Only the host configures hooks. A line file cannot: a line with a `hooks:` key is refused.

```yaml
hooks:
  allowed_hosts: [hooks.example.org, hooks.slack.com]   # exact names (port 443); host:port otherwise
  allow_private_addresses: false    # true only for local testing; warns at every start
  in_demo: false                    # hooks are off with `magister serve --demo` unless true
  link_base: null                   # default: public_origin (must be https)
  secrets:                          # where secrets are read; default: the environment
    provider: env                   # or: file, with dir: /run/secrets
  webhooks:
    - name: approvals
      url: https://hooks.example.org/magister
      secret: MAGISTER_HOOK_APPROVALS    # a NAME, never the value
      format: json                       # json | slack
      events: [gate.requested, andon.pulled]
      lines: [vendor_due_diligence]      # optional filter by line key
      timeout_seconds: 5                 # 1..30, one deadline for the whole attempt
      max_attempts: 3                    # 1..5
      queue_size: 1000                   # 1..10000
    - name: team_channel
      format: slack
      url_secret: MAGISTER_HOOK_SLACK_URL   # with slack the URL is itself a secret
      secret: MAGISTER_HOOK_SLACK_SIGNING
      events: [gate.requested, run.failed]
```

The server refuses to start when a secret is missing or unusable, an event is unknown, a URL's
host is not in `allowed_hosts`, or a URL has user info, an IP address, a zone id or a port that
is not allowed. Messages name the hook, never a secret.

## Verifying a notification (receivers must)

Every request is signed with the [Standard Webhooks](https://www.standardwebhooks.com/) scheme:

- `webhook-id`: the delivery id. It is the same on every retry: deduplicate on it.
- `webhook-timestamp`: Unix seconds, new on each attempt. Refuse anything more than five
  minutes off.
- `webhook-signature`: `v1,` + base64 of HMAC-SHA256 over `<id>.<timestamp>.<body>`.

The secret is in the form `whsec_<base64>`, and the key is the decoded bytes (at least 24).
Libraries for the scheme exist in most languages. Generate a secret with:

```bash
python -c "import base64, secrets; print('whsec_' + base64.b64encode(secrets.token_bytes(32)).decode())"
```

`event_seq` and `event_hash` name the exact audit record; a receiver can check them with
`GET /api/v1/runs/{id}/audit/verify`.

## Delivery, failures and the audit trail

- Delivery is asynchronous, after the event's record is stored, from one bounded queue and
  one worker per hook. A slow receiver delays only its own notifications.
- An attempt that times out, cannot connect, or gets `429` or `5xx` is retried (1 s, 4 s,
  16 s, with jitter). Other answers are final. Redirects are not followed.
- **Delivery is at least once**: deduplicate on `webhook-id`.
- When a queue is full, the oldest event that is not a `gate.requested` is dropped first.
- Every delivery is recorded in the engine's **control chain**: `hook.delivered`,
  `hook.failed` (with each attempt's HTTP status or error class) or `hook.dropped`. No URL is
  ever recorded or logged. Run chains do not change.
- When a notification about a run fails, the Control Room shows **notification not delivered**
  on the run and on its gate card.
- After a restart (with `persist_runs`), every gate that is still pending is notified once more,
  with `renotify: true` and a new `webhook-id`. Other events queued at a crash are lost.

## Destinations and the address guard

HTTPS only. At every attempt the name is resolved, every address is checked, and the connection
goes to a checked address. An address must be public (`is_global`, and not multicast, reserved
or private), and IPv6 forms that carry an IPv4 address (mapped, compatible, 6to4, NAT64,
Teredo) are unwrapped and checked too. So a hook cannot be pointed at `169.254.169.254`, a
loopback service or the internal network, even through DNS.

## Try it locally: "approval requested"

1. Make a secret and start the demo receiver (it prints every notification):

   ```bash
   export MAGISTER_HOOK_SECRET=$(python -c "import base64, secrets; print('whsec_' + base64.b64encode(secrets.token_bytes(32)).decode())")
   python deploy/hooks/receiver.py --port 8787
   ```

2. In another terminal, with the same `MAGISTER_HOOK_SECRET`, add to your server config:

   ```yaml
   hooks:
     allowed_hosts: ["127.0.0.1:8787"]   # host:port for any port but 443
     allow_private_addresses: true   # local test only
     in_demo: true                   # only if you use --demo
     link_base: http://127.0.0.1:8000
     webhooks:
       - name: local
         url: http://127.0.0.1:8787/hook
         secret: MAGISTER_HOOK_SECRET
         events: [gate.requested, run.completed, run.failed, andon.pulled]
   ```

3. Start `magister serve --config <file>`, start a run in the Control Room, and watch the
   receiver print `gate.requested … open http://127.0.0.1:8000/#/runs/…` as the run reaches
   its gate. Stop the receiver and start another run: the run page shows **notification not
   delivered**, and the control chain records `hook.failed`.

## For library users

```python
from magister import Engine
from magister.hooks import HookDispatcher, WebhookHook, observe
from magister.secrets import EnvSecretsProvider

secrets = EnvSecretsProvider()
dispatcher = HookDispatcher(
    [
        WebhookHook(
            name="approvals",
            url="https://hooks.example.org/magister",
            secret=secrets.get("MAGISTER_HOOK_APPROVALS"),
            events=frozenset({"gate.requested"}),
        )
    ],
    allowed_hosts={"hooks.example.org"},
    link_base="https://magister.example.org",
)
engine = Engine(handlers, audit_store=observe(store, dispatcher), audit_key=key)
# engine.restore(rebind)  # if you restore runs: always before bind
dispatcher.bind(engine)
dispatcher.renotify_pending(engine.runs())
...
dispatcher.close(timeout=10)
```

Run ids you choose yourself are sent as `null` (and so is the link) unless they look like
`run-<12 hex>`.

## Not covered yet

Queued notifications live in memory (a persistent outbox is the production gap); there is no
per-person routing, no email or Teams-specific format, no proxy and no wildcard hosts.
