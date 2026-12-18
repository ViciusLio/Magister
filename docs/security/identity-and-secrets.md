# Identity and secrets: providers, and how to plug in SSO and a vault today

Who is making a request, and where keys come from, are each behind one interface
([ADR 0021](../adr/0021-pluggable-identity-and-secrets.md), Accepted 2026-12-17). The beta mechanisms are
the defaults; production services plug in through the same interfaces.

| | Default (beta) | Also available | Later (native) |
|---|---|---|---|
| Identity (`identity:` in the server config) | `tokens`: bearer tokens, SHA-256 digests in the config | `trusted_header`: a signing-in proxy (oauth2-proxy + OIDC) names the person | `oidc` in the server |
| Secrets (`secrets:` in the models config) | `env`: environment variables | `file`: one file per secret in a private folder | a vault client |

Without these sections nothing changes.

## Single sign-on today: oauth2-proxy in front of the Control Room

[oauth2-proxy](https://oauth2-proxy.github.io/oauth2-proxy/) signs people in with your OIDC
provider (Entra ID, Okta, Keycloak, Google, ...) and forwards their requests with a header that
names them. The Control Room believes that header only from the proxy.

```
browser ──HTTPS──> TLS proxy ──> oauth2-proxy ──(X-Forwarded-Email)──> magister serve (127.0.0.1)
                                  │ OIDC sign-in, MFA
                                  └─> your identity provider
```

1. List the people in the server config as usual, with their role. Their id is what the proxy
   will send (here, the e-mail address). Each entry still needs a `token_sha256`: give it a
   random token you keep offline as break-glass, or one nobody keeps.

   ```yaml
   principals:
     - {id: vera@example.org, role: validator, token_sha256: "<digest>"}
     - {id: marco@example.org, role: manager, token_sha256: "<digest>"}
     - {id: ingest-bot, kind: agent, token_sha256: "<digest>"}   # scripts keep tokens
   public_origin: https://magister.example.org
   identity:
     provider: trusted_header
     header: X-Forwarded-Email
     trusted_proxies: [127.0.0.1]   # required: the proxy's own address, never implied
   ```

2. Run oauth2-proxy on the same host, forwarding to `http://127.0.0.1:8000`, with
   `--pass-user-headers=true` (it sets `X-Forwarded-Email` and `X-Forwarded-User`, replacing
   anything the browser sent) and `--email-domain` or an allowed-groups setting for who may
   pass. With `--set-xauthrequest` behind nginx `auth_request`, use `X-Auth-Request-Email`
   and make nginx set it with `proxy_set_header` (which replaces a client's copy). Caveats:
   - routes oauth2-proxy lets through without sign-in (`--skip-auth-route`) pass the
     client's own headers unless `--skip-auth-strip-headers` is on: check that it is on
     for your version, or have no such routes in front of the Control Room;
   - do not use `--pass-authorization-header`: every request would carry a Bearer ID token,
     which the Control Room checks as one of its own tokens and refuses (401 for everyone);
   - prefer an identity the provider verifies and nobody can edit: some providers let users
     change their e-mail or do not verify it. Use `X-Forwarded-User` (the subject) as the id
     in that case, or require verified e-mail at the proxy.
3. Start the Control Room with `magister serve --config server.yaml` (default
   `127.0.0.1:8000`). It keeps uvicorn from rewriting the client address from
   `X-Forwarded-For`, which the check depends on. Other launchers are refused: the app
   starts in this mode only when told the client address is the real peer
   (`app_from_config(..., peer_is_direct=True)`, which `magister serve` passes), and never
   while `FORWARDED_ALLOW_IPS` is set. With `--allow-remote` on another address,
   `trusted_proxies` must list only the proxy's address.
4. Open the public URL: the proxy signs you in, the page calls `GET /api/v1/session`, which
   opens a normal Magister session (HTTP-only cookie and CSRF token). To sign out, also sign
   out at the proxy (`/oauth2/sign_out`), or the next page load signs you in again.

What the server checks, whatever the proxy does:

- the header is believed only from `trusted_proxies`, which is required (loopback is never
  trusted unless listed: a proxy on the same host makes every remote user a loopback
  client); entries must be written without host bits and be no wider than /16 or /48;
- the header must be sent exactly once, at most 256 printable characters, and name a **human
  with a role** in `principals` (ignoring case). Someone the proxy admits but the config does
  not list gets 401; agents and systems cannot be named by a header;
- a bearer token, if present, decides alone (scripts and agents keep using tokens);
- every state-changing request still needs the session's CSRF token; a session is opened
  from the header only for a same-origin request;
- a header naming someone else than the session's owner ends that session, and so does a
  header that fails (unlisted person, sent twice, untrusted address): 401, no fallback to the
  cookie.

### The threat: header spoofing

**Anything that can reach the server without passing through the proxy can send the header and
be anyone in the config, an architect included.** The checks above limit that to the proxy's
address; they cannot tell the proxy from another process on that address. So:

- run `magister serve` and oauth2-proxy on a host or in a pod where no untrusted local user
  or process runs (every local user can connect to a loopback port);
- if they are on different hosts, set `trusted_proxies` to the proxy's address only, and let
  the network allow nothing else to reach the server's port;
- configure the proxy to **set** the header on every request, never to pass a client's copy
  through; test it by sending the header yourself through the public URL and checking that
  you are not that person;
- the server logs a warning (without the value, at most once a minute each) when the header
  comes from an untrusted address, is sent twice, or names someone not in the config: watch
  for it;
- this mode cannot be combined with the loopback demo mode (`--demo`), which shows tokens to
  signed-in loopback clients.

In this mode `magister serve` does not apply uvicorn's `X-Forwarded-For` rewriting (the check
needs the proxy's own address), so the auth-failure limiter counts failures per proxy address.

## A vault today: the file bridge or the env bridge

Model keys are looked up by the name in `api_key_env`. Where the name is looked up is chosen in
`magister.models.yaml`:

```yaml
secrets:
  provider: file        # default: env
  dir: /run/secrets     # relative paths are relative to this file
providers:
  anthropic:
    api_key_env: ANTHROPIC_API_KEY   # read from /run/secrets/ANTHROPIC_API_KEY
```

`magister models list` shows `file` as the key source; the key itself is never shown.

**File bridge.** Any secret manager that can write files works:

- Kubernetes secrets mounted as a volume: the files belong to root whatever `runAsUser` says,
  so set the pod's `fsGroup` and `defaultMode: 0440` (group-readable, accepted); the default
  `0644` is refused, and `0400` cannot be read by a non-root server (it fails closed);
- Vault Agent with a template per key into a `0700` folder (`perms = "0600"`);
- the Secrets Store CSI driver (AWS Secrets Manager, Azure Key Vault, GCP Secret Manager);
- Docker secrets (`/run/secrets`): Swarm mounts them `0444` by default, which is refused (set
  `mode: 0400` and the server's `uid`); Compose file secrets keep the host file's owner and
  mode, so the host file must belong to the server's user and be `600`.

On POSIX a secret file is refused when others have any access to it or its group can write to
it (`600`, `400`, `640` and `440` are accepted), when it belongs to someone other than you or
root, or when the folder it really sits in (after links) belongs to someone else or can be
written by group or others without the sticky bit. Links are followed (Kubernetes uses them)
and the file actually opened is the one checked. Folders above that one are not checked:
keep them unwritable by others too. Files are at
most 64 KiB of UTF-8; surrounding whitespace is stripped.

**On Windows** these checks cannot be made: mode bits do not describe who can read a file
there (NTFS ACLs do). So the folder is **refused** unless you state that you protected it.
Put the folder under your profile, remove inherited access for other users
(`icacls <dir> /inheritance:r /grant:r "%USERNAME%:(OI)(CI)F"`), then add
`allow_unchecked_permissions: true` to the `secrets:` section. Magister logs a warning when
the provider starts.

**Env bridge.** Keep `provider: env` (the default) and let the secret manager set the
variables: `vault agent` with `exec`, `envconsul`, `aws-vault exec`, `op run`, a Kubernetes
`secretKeyRef`, or your CI's secret store. Environment variables can be read by the same user's
processes and end up in crash dumps more easily than files; prefer the file bridge on shared
hosts.

The audit HMAC key is not yet read through this interface: it still comes from
`MAGISTER_AUDIT_KEY` or `audit_key_file` (see [Control Room](../control-room.md)).

## What a native provider would add later

- **OIDC in the server** removes the proxy and with it the header-spoofing threat: the server
  runs the authorisation-code flow with PKCE, validates ID tokens against the issuer's keys,
  maps a verified group or claim to a role, ends sessions with the token, and can accept
  bearer JWTs from scripts. It is a new `IdentityProvider` and one more `provider:` value.
- **A vault client** fetches keys over an authenticated API with leases, renews and rotates
  them without a restart, never writes them to disk, and leaves the access log at the secret
  manager. It is a new `SecretsProvider`.

Both are additive: the contract tests (`tests/test_identity_contract.py`,
`tests/test_secrets_contract.py`) take a new implementation by adding one entry to their
`IMPLEMENTATIONS` table.
