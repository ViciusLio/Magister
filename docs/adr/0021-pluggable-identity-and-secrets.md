# ADR 0021 — Identity and secrets behind pluggable providers

- Status: **Proposed** (2026-12-17), awaiting the Architect's decision. It changes how the
  Control Room authenticates people and where model keys come from (AGENTS.md: security
  changes get a second-model review; see "Review").
- Date: 2026-12-17
- Depends on: ADR 0006 (Control Room), ADR 0007 (live adapters, keys by env var), ADR 0010
  (live lines in the Control Room). Applies rule 4 of ADR 0019 (beta-to-production
  compatibility rules, Proposed, PR #26).
- Numbering: 0012 to 0015 and 0017 to 0020 are used on open branches; 0016 is left for a
  session that may hold it. Renumber at merge if needed.

## Context

The beta runs on home-made mechanisms: people are identified by bearer tokens whose SHA-256
digests sit in the server config (`TokenDirectory`), and model keys are read from the
environment variable each provider names (`api_key_env` in `magister.models.yaml`). Both were
written as closed choices: the app called `TokenDirectory.lookup` directly, and `resolve()`
read `env[api_key_env]` directly.

Production needs single sign-on (OIDC, with the organisation's MFA and leaver process) and a
secret manager (Vault, a cloud secret manager, Kubernetes secrets). ADR 0019 rule 4 asks for
both to be providers behind an interface, with the beta mechanism as the first provider, so
that production adds a provider instead of rewriting the check. It also asks for contract tests
that every implementation passes.

## Decision

### 1. `IdentityProvider` (module `magister.server.identity`)

```python
class IdentityProvider(Protocol):
    name: str
    def principals(self) -> Sequence[Principal]: ...       # the engine's directory
    def authenticate(self, credentials: Credentials) -> Principal | None: ...

@dataclass(frozen=True)
class Credentials:
    token: str | None                       # bearer token, or the one typed at sign-in
    headers: Mapping[str, tuple[str, ...]]  # every value of every header, names lower-case
    peer: str | None                        # the address that opened the connection
```

The contract (tested against every implementation): the answer is a principal from
`principals()` or None; nothing a client sends makes it raise; no credentials and unknown
credentials give None; the same credentials give the same answer; no token and no header
value is ever logged. Authorisation does not move: the principal's role is still checked by
the engine (ADR 0006).

The Control Room builds `Credentials` from the request and asks the configured provider, both
for a bearer token and, when there is no token, for an identity the request carries itself
(a header). Sessions, CSRF tokens, the failure limiter and the security middleware are
unchanged and apply to every provider.

Implementations:

- **`TokenDigestIdentity`** (`provider: tokens`, the default): the beta's token digests,
  unchanged. It answers only to a token. One hardening comes with it: a token holding a lone
  UTF-16 surrogate makes digest hashing raise; the provider now answers None, as the contract
  requires. Over HTTP this was not reachable (the request model already refuses such a token
  with a 422), so the server's behaviour does not change.
- **`TrustedHeaderIdentity`** (`provider: trusted_header`, off by default): a reverse proxy
  that has already signed the person in (oauth2-proxy in front of an OIDC provider is the
  usual set-up) names them in a header such as `X-Forwarded-Email`. Rules:
  - The header is believed only when the connection comes from `trusted_proxies`. Without
    that list, the server refuses to start unless it listens on loopback only, and then trusts
    loopback only. A list covering every address (`0.0.0.0/0`, `::/0`) is refused.
  - The header must be a custom `X-` header, not one with another meaning (`Authorization`,
    `Cookie`, `X-Forwarded-For`, `X-CSRF-Token`, ...). It must arrive exactly once, with at
    most 256 printable characters.
  - The value must be the id (ignoring case) of a **human with a role** in the server config's
    `principals`. A person the proxy admits but the config does not list gets nothing: the
    config stays the list of who may act and with which role. Agents and systems cannot be
    named by a header.
  - A presented token decides alone (a wrong token is not rescued by a valid header), so
    scripts and agents keep their bearer tokens.
  - In the browser, `GET /api/v1/session` with the header opens a normal Magister session
    (HTTP-only cookie and CSRF token), so the page works unchanged and every state-changing
    request still needs the CSRF token. Read-only requests are accepted on the header alone.
    A request whose header names someone else than the session's principal ends that
    session.
  - With this provider, `magister serve` does not turn on uvicorn's proxy-header rewriting:
    the provider must see the proxy's own address, not the one the proxy forwards.

**Threat: header spoofing.** Anything that can open a connection to the server without
passing through the proxy can send the header and be anyone listed in the config. The
mitigations above (peer allowlist, loopback default, refusal to start on an open bind without
an allowlist, single header, listed humans only) narrow who can do that to the proxy and to
processes on the proxy's own address; they do not remove it. On a shared host every local
user can reach a loopback port: run the server and the proxy on a host (or in a pod) where no
untrusted local process runs. The proxy must overwrite the header on every request, never pass
a client's own copy through. See [identity and secrets](../security/identity-and-secrets.md).

### 2. `SecretsProvider` (module `magister.secrets`, core)

```python
class SecretsProvider(Protocol):
    name: str                                   # "env", "file": shown as the key source
    def get(self, name: str) -> Secret | None: ...
```

The contract (tested against every implementation): names are 1 to 64 of `A-Z`, `0-9` and
`_`, starting with a letter, and anything else is refused before any lookup (no path, glob or
expansion); unset or blank gives None; surrounding whitespace is stripped; a value is returned
only inside `Secret` (whose `repr`, `str`, f-string and pickle never show it) and never
appears in a log line or an exception message; an unsafe source raises `SecretsError` and
never falls back to another source.

`Secret` moves from `magister.live.config` to `magister.secrets`; `magister.live.Secret` stays
as a re-export.

Implementations:

- **`EnvSecretsProvider`** (`provider: env`, the default): the environment variable of that
  name, exactly as `api_key_env` always worked.
- **`FileSecretsProvider`** (`provider: file`, `dir: <folder>`): the file `<dir>/<NAME>`, the
  layout Docker and Kubernetes secrets, Vault Agent templates and secret-manager CSI drivers
  write. On POSIX a file is refused when others have any access to it or its group can write
  it (so `600`, `400`, `640` and `440` are accepted), when it belongs to someone other than
  the current user or root, or when its folder can be written by group or others without the
  sticky bit; the folder itself is checked when the provider is built. Links are followed (as
  Kubernetes mounts use them) and the file actually opened is the one checked. Files are capped
  at 64 KiB and must be UTF-8. **On Windows** mode bits do not describe access (NTFS ACLs do),
  so no permission check is made; a warning says so once, and the docs say to protect the
  folder with ACLs.

### 3. Selection by configuration, current behaviour by default

- Server config: an optional `identity:` section, `provider: tokens` by default. Settings
  that only make sense for another provider are refused with `tokens`.
- Models config: an optional `secrets:` section, `provider: env` by default; a relative `dir`
  is relative to the models file. Keys named by `api_key_env` come only from the selected
  provider; inline `api_key` keeps its own file checks.
- Without either section, behaviour is identical to before; the existing test suite passes
  unchanged.

### 4. What a native provider would add later

- **OIDC in the server** (an `OidcIdentity` provider): the authorisation-code flow with PKCE,
  ID-token validation against the issuer's keys, group or claim to role mapping, session
  lifetime bound to the token, and back-channel logout. It removes the proxy as a component
  and the header-spoofing threat, at the cost of a security-sensitive dependency in the
  server. The `Credentials` shape already carries what a bearer JWT check needs (the token).
- **A vault client** (a `VaultSecrets` provider): leases and renewal, rotation without
  restart, audit at the secret manager, and secrets that never touch the file system. The
  `get(name)` shape stays; a provider may need a cache with an expiry.
- Both are additive: a new provider class, one more value of `provider:`, and the existing
  contract tests run against it unchanged.

## Consequences

- Production identity and secrets are a configuration choice today, through a bridge
  (oauth2-proxy, a secrets folder), and a new provider tomorrow; no caller changes.
- The trusted-header mode adds an attack surface (header spoofing) that the default mode
  does not have. It is off unless configured and refuses unsafe binds.
- In trusted-header mode every person still needs a `token_sha256` entry in the config, because
  `principals` entries require one. That token works as a break-glass credential; it can also
  be a random value nobody keeps. Making the digest optional for header-only people is left
  for later (it changes the config schema).
- In trusted-header mode the auth-failure limiter counts per proxy address (uvicorn no longer
  rewrites the client address), so bearer-token failures from everyone behind the proxy share
  one counter. Only failures are affected; a correct token is always accepted.

## Production gap (ADR 0019 rule 6)

- Area: identity and secrets in [production readiness](../production-readiness.md) (PR #26).
- Still missing for production: a native OIDC provider and a vault client (section 4); the
  audit HMAC key is still read by `load_audit_key` (env var or key file) and not yet through
  `SecretsProvider`, and has no key id for rotation (ADR 0019 rule 4); no group-to-role
  mapping from the identity provider (roles stay in the config); no ACL check on Windows.
- Follows ADR 0019 rules 1 to 4: both mechanisms are Protocols with the beta implementation
  first, selected in one place per host, with contract tests run against two independent
  implementations each. The configuration keys are additive and optional (rule 3).

## Alternatives considered

- **Native OIDC now.** More secure in the end (no proxy, no header), but a large
  security-sensitive feature for the beta. The proxy bridge gives SSO today with a
  well-known, separately maintained component.
- **Header identity without a peer allowlist** ("the proxy is in front, so it is fine"). The
  common failure of this pattern: one port opened by mistake and anyone is the architect.
  Refused.
- **Roles from a proxy header (groups).** Convenient, but it moves the list of who may act from
  the audited config into the identity provider's group admin. Left for a native provider with
  verified claims.
- **A `MAGISTER_SECRETS_DIR` environment variable instead of a config section.** Simpler, but
  an ambient switch that changes where keys come from without a trace in the config. Refused.

## Review

Second-model review: pending (AGENTS.md requires one for security changes). The PR asks for
it; findings and fixes will be recorded here.
