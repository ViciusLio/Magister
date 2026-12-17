# Identity and secrets: providers, and how to plug in SSO and a vault today

Who is making a request, and where keys come from, are each behind one interface
([ADR 0021](../adr/0021-pluggable-identity-and-secrets.md), Proposed). The beta mechanisms are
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
     # trusted_proxies: [10.0.0.5]   # needed only if magister serve is not on loopback
   ```

2. Run oauth2-proxy on the same host, forwarding to `http://127.0.0.1:8000`, with
   `--pass-user-headers=true` (it sets `X-Forwarded-Email` and `X-Forwarded-User`, replacing
   anything the browser sent) and `--email-domain` or an allowed-groups setting for who may
   pass. With `--set-xauthrequest` behind nginx `auth_request`, use `X-Auth-Request-Email`
   and make nginx set it with `proxy_set_header` (which replaces a client's copy).
3. Start the Control Room on loopback: `magister serve --config server.yaml` (default
   `127.0.0.1:8000`). With `--allow-remote` on another address, `trusted_proxies` is
   required and must list only the proxy's address.
4. Open the public URL: the proxy signs you in, the page calls `GET /api/v1/session`, which
   opens a normal Magister session (HTTP-only cookie and CSRF token). To sign out, also sign
   out at the proxy (`/oauth2/sign_out`), or the next page load signs you in again.

What the server checks, whatever the proxy does:

- the header is believed only from `trusted_proxies` (loopback by default, and then only when
  the server itself listens on loopback); it refuses to start on an open address without the
  list, and refuses a list covering every address;
- the header must be sent exactly once, at most 256 printable characters, and name a **human
  with a role** in `principals` (ignoring case). Someone the proxy admits but the config does
  not list gets 401; agents and systems cannot be named by a header;
- a bearer token, if present, decides alone (scripts and agents keep using tokens);
- every state-changing request still needs the session's CSRF token; a header naming someone
  else than the session's owner ends that session.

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
- the server logs a warning (without the value) when the header comes from an untrusted
  address, is sent twice, or names someone not in the config: watch for it.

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

- Kubernetes secrets mounted as a volume (`defaultMode: 0400`, and `runAsUser` so the files
  belong to the server's user; the default `0644` is refused);
- Vault Agent with a template per key into a `0700` folder (`perms = "0600"`);
- the Secrets Store CSI driver (AWS Secrets Manager, Azure Key Vault, GCP Secret Manager);
- Docker / Compose secrets (`/run/secrets`).

On POSIX a secret file is refused when others have any access to it or its group can write to
it (`600`, `400`, `640` and `440` are accepted), when it belongs to someone other than you or
root, or when its folder can be written by group or others without the sticky bit. Links are
followed (Kubernetes uses them) and the file actually opened is the one checked. Files are at
most 64 KiB of UTF-8; surrounding whitespace is stripped.

**On Windows** these checks are not made: mode bits do not describe who can read a file there
(NTFS ACLs do). Magister logs a warning when the provider starts. Put the folder under your
profile and remove inherited access for other users
(`icacls <dir> /inheritance:r /grant:r "%USERNAME%:(OI)(CI)F"`).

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
