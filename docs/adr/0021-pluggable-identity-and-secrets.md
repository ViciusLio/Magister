# ADR 0021 — Identity and secrets behind pluggable providers

- Status: **Accepted** by the Architect, 2026-12-17, with decisions A to D below ("Architect
  decisions"). It changes how the Control Room authenticates people and where model keys
  come from (AGENTS.md: security changes get a second-model review; two were done, see
  "Review").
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

    def principals(self) -> Sequence[Principal]: ...  # the engine's directory
    def authenticate(self, credentials: Credentials) -> Principal | None: ...
    def asserts_identity(
        self, credentials: Credentials
    ) -> bool: ...  # a header claim, valid or not


@dataclass(frozen=True)
class Credentials:
    token: str | None  # bearer token, or the one typed at sign-in
    headers: Mapping[str, tuple[str, ...]]  # every value of every header, names lower-case
    peer: str | None  # the address that opened the connection
```

The contract (tested against every implementation): the answer is a principal from
`principals()` or None; nothing a client sends makes it raise; no credentials and unknown
credentials give None; the same credentials give the same answer; no token and no header
value is ever logged; `asserts_identity` is True whenever the request itself (not a token)
proved someone, and False whenever a token is presented. Authorisation does not move: the principal's role is still checked by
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
  - The header is believed only when the connection comes from `trusted_proxies`, which is
    **required**: the server refuses to start without it, even when it listens on loopback.
    Loopback is never trusted implicitly, because a proxy on the same host makes every remote
    user a loopback client. Entries are addresses or networks written without host bits
    (`10.0.0.5/8` is a typo and refused), no wider than /16 (IPv4) or /48 (IPv6).
  - The header must be a custom `X-` header that names a person, not one with another meaning
    (`Authorization`, `Cookie`, `X-CSRF-Token`, `X-Requested-With`, `X-Original-URL`, and of
    the `X-Forwarded-*` family everything except `-Email`, `-User` and
    `-Preferred-Username`). It must arrive exactly once, with at most 256 printable
    characters.
  - The value must be the id (ignoring case) of a **human with a role** in the server config's
    `principals`. A person the proxy admits but the config does not list gets nothing: the
    config stays the list of who may act and with which role. Agents and systems cannot be
    named by a header.
  - A presented token decides alone (a wrong token is not rescued by a valid header), so
    scripts and agents keep their bearer tokens.
  - In the browser, `GET /api/v1/session` with the header opens a normal Magister session
    (HTTP-only cookie and CSRF token), so the page works unchanged and every state-changing
    request still needs the CSRF token. Read-only requests are accepted on the header alone.
    A session is opened this way only for a same-origin request (`Sec-Fetch-Site`
    `same-origin` or `none`, or absent), so a cross-site link cannot replace the person's
    session.
  - A request whose header names someone else than the session's principal ends that
    session. So does a header claim that fails (an unlisted person, a header sent twice, an
    untrusted address): it gets 401 and never falls back to the session cookie.
  - With this provider, `magister serve` does not turn on uvicorn's proxy-header rewriting:
    the provider must see the proxy's own address, not the one the proxy forwards.
    The app cannot see whether the ASGI server rewrote the client address, so this mode
    **fails closed** (decision D): it starts only when the launcher states that the client
    address is the real peer (`app_from_config(..., peer_is_direct=True)`, which
    `magister serve` passes because it turns proxy headers off), and never while
    `FORWARDED_ALLOW_IPS` is set (uvicorn and gunicorn rewrite the address then). Without the
    statement, for example uvicorn started by hand with its default proxy headers, the
    server refuses to start.
  - Warnings that any client can trigger (untrusted address, header sent twice, unlisted
    person) are logged at most once a minute each, with a count, and never with the value.
  - It must not be combined with the loopback demo mode of ADR 0020 (PR #28, `--demo`, which
    shows tokens to signed-in loopback clients): a proxy on the same host makes every remote
    user a loopback client (decision A). `identity_provider_kind(config)` and
    `DEMO_REFUSAL` in `magister.server.identity_config` are what `--demo`'s check calls; the
    refusal itself lands with that mode.

**Threat: header spoofing.** Anything that can open a connection to the server without
passing through the proxy can send the header and be anyone listed in the config. The
mitigations above (a required peer allowlist, single header, listed humans only, failed
claims ending the session) narrow who can do that to the proxy and to processes on the
proxy's own address; they do not remove it. On a shared host every local
user can reach a loopback port: run the server and the proxy on a host (or in a pod) where no
untrusted local process runs. The proxy must overwrite the header on every request, never pass
a client's own copy through. See [identity and secrets](../security/identity-and-secrets.md).

### 2. `SecretsProvider` (module `magister.secrets`, core)

```python
class SecretsProvider(Protocol):
    name: str  # "env", "file": shown as the key source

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
  the current user or root, or when the folder it really sits in (after links) belongs to
  someone else or can be written by group or others without the sticky bit; the configured
  folder is checked the same way when the provider is built. Folders above those are not
  checked: they must not be writable by others either (documented). Links are followed (as
  Kubernetes mounts use them) and the file actually opened is the one checked. Files are capped
  at 64 KiB and must be UTF-8. **On Windows** mode bits do not describe access (NTFS ACLs do),
  so the checks cannot be made and the provider **refuses** the folder (decision B), unless
  the models config sets `secrets: {allow_unchecked_permissions: true}`, an explicit
  statement that the folder is protected with ACLs; it then warns once per folder.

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

- Area: identity and secrets in the production-readiness checklist (`docs/production-readiness.md`, added by PR #26).
- Still missing for production: a native OIDC provider and a vault client (section 4); the
  audit HMAC key is still read by `load_audit_key` (env var or key file) and not yet through
  `SecretsProvider`, and has no key id for rotation (ADR 0019 rule 4); no group-to-role
  mapping from the identity provider (roles stay in the config); no ACL check on Windows (the
  file provider refuses there unless told the folder is protected).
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

## Architect decisions (2026-12-17)

- **A.** `trusted_header` and the loopback demo mode (`--demo`, ADR 0020) are refused
  together, in code. This side exposes `identity_provider_kind` and `DEMO_REFUSAL` (tested);
  the check in `--demo` is added by PR #28, or by this branch if #28 merges first.
- **B.** The file secrets provider refuses folders whose permissions cannot be checked
  (Windows) unless `allow_unchecked_permissions: true` is set, which logs a warning.
- **C.** Existing `api_key_env` names keep working (no N-1 break, ADR 0019 rule 3).
  Checked: 0.1.0b1 already accepted only upper-case names (`[A-Z][A-Z0-9_]{0,63}`, the same
  rule as `SECRET_NAME`) and refused a lower-case one at load with "api_key_env must be an
  env var NAME"; every preset uses upper case. Behaviour is unchanged and a test pins it, so
  no mapping was needed.
- **D.** (From the second review, rated critical.) The trusted-header peer check must not
  depend on the launcher: it fails closed as described in section 1.

## Review

Second-model review (2026-12-17, a different model than the author, read-only, with probes).
Findings and what was done:

1. Medium: a header claim that failed (unlisted person, sent twice) fell back to the existing
   session cookie, so the previous person stayed signed in. Fixed: `asserts_identity` in the
   Protocol; a failed claim ends the session with a 401. Regression tests in
   `tests/server/test_identity_http.py` and the contract suite.
2. Medium (docs): the Kubernetes recipe was wrong (`runAsUser` does not change the owner of
   secret files). Fixed: `fsGroup` with `defaultMode: 0440`; Swarm and Compose caveats added.
3. Low: `trusted_proxies` accepted `10.0.0.5/8` as `10.0.0.0/8` and halves of the address
   space. Fixed: host bits refused, networks no wider than /16 and /48.
4. Low: the peer check holds only under `magister serve`. Documented as the only supported
   launcher in this mode; the CLI switch is now tested.
5. Low: connection headers (`X-Forwarded-Port`, `X-Requested-With`, ...) were accepted as the
   identity header. Fixed: refused.
6. Low: a cross-site navigation to `/api/v1/session` could replace a person's session.
   Fixed: a session is opened from the header only for same-origin requests.
7. Low: the file provider did not check the owner of the folder a linked file really sits in,
   and checked the configured folder for other-write only. Fixed (owner and 0o022); ancestors
   are documented as the operator's job.
8. Low (docs): oauth2-proxy caveats (skip-auth routes, `--pass-authorization-header`,
   unverified or mutable e-mail claims). Added to the guide.
9. Nits: client-triggerable warnings throttled; the Windows warning once per folder; read
   errors wrapped in `SecretsError`.

A second review (Sonnet, on d80fc88, "accept with changes") raised the launcher dependency
as critical, which became decision D, and asked for decisions A to C, recorded above.

Also from the project supervisor: `trusted_proxies` is now required (no implicit loopback
trust), and ids with capitals in the config match headers in any case (tested with "Anna").

The review's claims about Kubernetes and oauth2-proxy come from the reviewer's knowledge and
were not checked on a cluster or a running proxy; the POSIX permission tests run in CI on
Linux only (this PC is Windows).
