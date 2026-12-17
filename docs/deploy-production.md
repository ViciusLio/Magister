# Production deployment: image and Helm chart

> **Status: beta packaging, built and tested in CI only.** The image and the chart below are
> the production-shaped packaging of the Control Room. They are **not** a complete production
> platform: read [What is still missing](#what-is-still-missing) before you put real people
> and real model keys behind it. The demo image (`deploy/Dockerfile`, `deploy/compose.yaml`) is
> a different thing and must never serve real users.

Italian: [deploy-production.it.md](deploy-production.it.md).

## What this gives you

| Piece | Where | What it is |
|---|---|---|
| Production image | `deploy/prod/Dockerfile` | Multi-stage build; installs the core and the `data` pack from **wheels** built in the first stage (no editable install, no source tree); base image pinned by digest; numeric non-root user `10001`; works with a **read-only root filesystem** (writable: `/data` and `/tmp` only); pip, setuptools, apt and bash removed from the final image; `HEALTHCHECK` on `/healthz`; OCI labels (title, version, revision, source, licence, base). No configuration and no secret inside. |
| Helm chart | `deploy/helm/magister/` | A single-replica Deployment (`Recreate`), Service, PVC, ServiceAccount without a token, NetworkPolicy, optional Ingress, startup/readiness/liveness probes, OTel environment. Pod and container security contexts: `runAsNonRoot`, `readOnlyRootFilesystem`, `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]`, seccomp `RuntimeDefault`. |
| CI | `.github/workflows/prod-image.yml` | See [What CI checks](#what-ci-checks). |

Nothing in the chart's values is a secret. Tokens, the audit key and model keys come from
Kubernetes Secrets that **you** create (or that an operator such as External Secrets creates)
and that the values only **name**.

## Install

1. Make the server config and the audit key (see [control-room.md](control-room.md)). Only the
   SHA-256 digests of the tokens go into the config; `public_origin` must be the `https://`
   address of your TLS-terminating ingress, because the image binds all interfaces and the
   server refuses that without it.

   ```yaml
   # server.yaml
   principals:
     - {id: anna,  role: architect, token_sha256: "<digest>"}
     - {id: vera,  role: validator, token_sha256: "<digest>"}
     - {id: hugo,  role: validator, token_sha256: "<digest>"}
     - {id: marco, role: manager,   token_sha256: "<digest>"}
   public_origin: https://magister.example.org
   ```

2. Create the Secret (do not commit these files):

   ```bash
   kubectl create namespace magister
   kubectl -n magister create secret generic magister-config \
     --from-file=server.yaml --from-file=audit.key
   ```

3. Install:

   ```bash
   helm install magister deploy/helm/magister -n magister \
     --set config.existingSecret=magister-config \
     --set image.digest=sha256:<digest of the released image> \
     --set ingress.enabled=true --set ingress.className=nginx --set ingress.host=magister.example.org
   ```

   The chart refuses to render without `config.existingSecret`, and refuses
   `database.type=postgres` (not implemented yet) instead of ignoring it.

Main values (see `values.yaml` for all of them): `image.*`, `config.*`, `database.type`,
`persistence.*`, `otel.*`, `resources`, `podSecurityContext`, `securityContext`, `probes.*`,
`serviceAccount.*`, `service.*`, `ingress.*`, `networkPolicy.*`.

### Design choices worth knowing

- **One replica, `Recreate`.** Run state lives in the server's memory and the audit store is a
  SQLite file on a ReadWriteOnce volume: there is one writer. Restarting the pod loses the runs
  in progress (their audit chains stay verifiable, [control-room.md](control-room.md)).
- **The PVC is kept on `helm uninstall`** (`helm.sh/resource-policy: keep`): the audit database
  is evidence. `persistence.enabled=false` uses an `emptyDir` and the audit is **lost** when the
  pod moves: never in production.
- **Probes send `Host: 127.0.0.1`.** The server answers 400 to any other Host than a loopback
  name or its public origin (DNS-rebinding defence); the kubelet would otherwise send the pod IP.
- **The audit key is an environment variable from a Secret**, not a mounted file: the server
  refuses a key file readable by the group, and Kubernetes adds group read to Secret files when
  `fsGroup` is set (which the PVC needs).
- **NetworkPolicy defaults:** ingress only from an `ingress-nginx` namespace; egress only to DNS.
  Open `networkPolicy.egress.https` for live model providers and add a rule under
  `networkPolicy.egress.extra` for your OTLP collector. A CNI that does not enforce
  NetworkPolicy ignores all of this.
- **TLS is not terminated by the pod.** The ingress (or a service mesh) must do it; the server
  then runs in "remote mode" (HSTS, Secure cookies, `X-Forwarded-*` trusted from loopback only).

### OpenTelemetry

Off by default (the image sets the three exporters to `none`). With `otel.enabled=true` and
`otel.endpoint=http://collector:4318` the chart sets the standard `OTEL_*` variables and the
image starts through `opentelemetry-instrument` ([observability.md](observability.md)).
Exporter headers come from an existing Secret (`otel.headersSecret`), never from values.

## What CI checks

`.github/workflows/prod-image.yml` runs on pull requests and pushes to `main` that touch the
image, the chart, the source or the workflow, and needs **no Docker on any developer machine**:

1. **image**: buildx build (no push); labels; user `10001`, no pip/apt/bash; run **read-only,
   all capabilities dropped, no-new-privileges**; `curl /healthz`; the image's own `HEALTHCHECK`
   turns healthy; an API call is 401 without a token and works with one; a foreign `Host` gets
   400; the container log holds neither the token nor the key; **SBOM** (SPDX, syft); **Trivy**
   scan of the SBOM, failing on **CRITICAL** (fixed vulnerabilities only; HIGH is printed, not
   enforced).
2. **chart**: `helm lint --strict`; `helm template` for six value sets, each validated with
   `kubeconform -strict` against Kubernetes 1.30; the chart refuses a missing secret, Postgres
   and OTel without an endpoint; the rendered pod keeps its security posture and contains no Secret.
3. **cluster**: the built image is loaded into a **kind** cluster, the chart is installed with
   `--wait`, the pod must become Ready, be hardened, serve `/healthz` and answer an authenticated
   call through a port-forward, and survive a `rollout restart`.
4. **publish** (tags `v*` only): see below.

All third-party actions are pinned to commit SHAs; kubeconform is pinned by version and SHA-256.

## Publishing (documented, not triggered)

On a tag `v<version>` (the version must equal `src/magister/__init__.py`) the `publish` job,
after the three jobs above are green, builds and pushes
`ghcr.io/viciuslio/magister-control-room:<version>` with an SBOM and provenance attestation,
**signs the image by digest with keyless cosign** (the identity is the workflow's OIDC token; no
key exists anywhere), then packages and pushes the chart to `oci://ghcr.io/viciuslio/charts` and
signs it. Verify with:

```bash
cosign verify ghcr.io/viciuslio/magister-control-room@sha256:<digest> \
  --certificate-identity-regexp '^https://github.com/ViciusLio/Magister/' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

**This path has never run.** Before the first tag: make sure GHCR packages are allowed for the
repository, decide the tag policy with the release process ([releasing.md](releasing.md)), and
expect to fix small things on the first real run (package visibility, chart repository name).

## What is still missing

Honest status, in decreasing order of importance for a real deployment:

- **PostgreSQL store.** The audit database is SQLite on one volume, one writer, no HA. The chart
  has a `database.type` switch that only accepts `sqlite`; the Postgres DSN (from a Secret) is
  designed and **not implemented**. Work is in a separate PR.
- **OIDC / SSO.** Identity is a static list of principals with token digests in a config file.
  No login against your identity provider, no group mapping, no token rotation without
  editing the Secret and restarting. Separate PR; SSO modules are enterprise-boundary work
  ([AGENTS.md](../AGENTS.md)).
- **Secrets from a vault.** The chart consumes Kubernetes Secrets; filling them from a vault
  (External Secrets, CSI driver) is your cluster's job and is not packaged here. Separate PR.
- **Run state in memory.** A restart interrupts live runs; there is no horizontal scaling.
- **Dependencies are not hash-locked.** The wheels of Magister are built from the tag, but their
  dependencies are resolved from PyPI at build time. The SBOM records what was resolved and the
  scan checks it, but two builds of the same commit can differ. A hash-locked requirements file
  is future work.
- **Not distroless.** The runtime is Debian slim without pip, apt and bash, but with `dash` and
  the base's libraries; Trivy will keep finding unfixed Debian issues (HIGH and below).
- **Single architecture tested.** CI builds and runs `linux/amd64` only.
- **Never run against a real cluster.** kind is a smoke test, not a proof for your cloud, your
  ingress controller or your CNI. NetworkPolicy enforcement in particular depends on the CNI.
- **No backup or restore procedure** for the audit database yet; snapshot the PVC.
- **Not a security audit.** Gate and audit behaviour are those of the engine; this packaging
  adds isolation, not new guarantees. Nothing here is legal advice or an AI Act conformity claim.
