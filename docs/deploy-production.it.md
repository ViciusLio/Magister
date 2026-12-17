# Deploy in produzione: immagine e chart Helm

> **Stato: packaging beta, costruito e testato solo in CI.** L'immagine e il chart qui sotto
> sono il packaging "da produzione" della Control Room. **Non** sono una piattaforma di
> produzione completa: leggi [Cosa manca ancora](#cosa-manca-ancora) prima di mettere persone
> vere e chiavi di modelli vere dietro di essi. L'immagine demo (`deploy/Dockerfile`,
> `deploy/compose.yaml`) è un'altra cosa e non deve mai servire utenti reali.

English: [deploy-production.md](deploy-production.md).

## Cosa offre

| Pezzo | Dove | Cos'è |
|---|---|---|
| Immagine di produzione | `deploy/prod/Dockerfile` | Build multi-stage; installa il core e il pack `data` da **wheel** costruite nel primo stadio (niente installazione editabile, niente sorgenti); base fissata per digest; utente non-root numerico `10001`; funziona con **filesystem root in sola lettura** (scrivibili solo `/data` e `/tmp`); pip, setuptools, apt e bash tolti dall'immagine finale; `HEALTHCHECK` su `/healthz`; etichette OCI (titolo, versione, revisione, sorgente, licenza, base). Nessuna configurazione e nessun segreto dentro. |
| Chart Helm | `deploy/helm/magister/` | Deployment a una replica (`Recreate`), Service, PVC, ServiceAccount senza token, NetworkPolicy, Ingress opzionale, probe di startup/readiness/liveness, variabili OTel. Security context di pod e container: `runAsNonRoot`, `readOnlyRootFilesystem`, `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]`, seccomp `RuntimeDefault`. |
| CI | `.github/workflows/prod-image.yml` | Vedi [Cosa controlla la CI](#cosa-controlla-la-ci). |

Nei values del chart non c'è nessun segreto. Token, chiave di audit e chiavi dei modelli stanno
in Secret Kubernetes che crei **tu** (o che crea un operatore come External Secrets) e che i
values si limitano a **nominare**.

## Installazione

1. Prepara la config del server e la chiave di audit (vedi [control-room.md](control-room.md)).
   Nella config vanno solo i digest SHA-256 dei token; `public_origin` deve essere l'indirizzo
   `https://` del tuo ingress che termina TLS, perché l'immagine si lega a tutte le interfacce e
   il server lo rifiuta senza.

   ```yaml
   # server.yaml
   principals:
     - {id: anna,  role: architect, token_sha256: "<digest>"}
     - {id: vera,  role: validator, token_sha256: "<digest>"}
     - {id: hugo,  role: validator, token_sha256: "<digest>"}
     - {id: marco, role: manager,   token_sha256: "<digest>"}
   public_origin: https://magister.example.org
   ```

2. Crea il Secret (non committare questi file):

   ```bash
   kubectl create namespace magister
   kubectl -n magister create secret generic magister-config \
     --from-file=server.yaml --from-file=audit.key
   ```

3. Installa:

   ```bash
   helm install magister deploy/helm/magister -n magister \
     --set config.existingSecret=magister-config \
     --set image.digest=sha256:<digest dell'immagine rilasciata> \
     --set ingress.enabled=true --set ingress.className=nginx --set ingress.host=magister.example.org
   ```

   Il chart non si renderizza senza `config.existingSecret` e rifiuta `database.type=postgres`
   (non ancora implementato) invece di ignorarlo.

Values principali (tutti in `values.yaml`): `image.*`, `config.*`, `database.type`,
`persistence.*`, `otel.*`, `resources`, `podSecurityContext`, `securityContext`, `probes.*`,
`serviceAccount.*`, `service.*`, `ingress.*`, `networkPolicy.*`.

### Scelte di progetto da sapere

- **Una replica, `Recreate`.** Lo stato dei run sta nella memoria del server e l'audit è un file
  SQLite su un volume ReadWriteOnce: c'è un solo scrittore. Riavviare il pod fa perdere i run in
  corso (le loro catene di audit restano verificabili, [control-room.md](control-room.md)).
- **Il PVC resta dopo `helm uninstall`** (`helm.sh/resource-policy: keep`): il database di audit
  è una prova. Con `persistence.enabled=false` si usa un `emptyDir` e l'audit si **perde** quando
  il pod si sposta: mai in produzione.
- **Le probe mandano `Host: 127.0.0.1`.** Il server risponde 400 a qualunque Host che non sia un
  nome di loopback o la sua origine pubblica (difesa dal DNS rebinding); il kubelet manderebbe
  l'IP del pod.
- **La chiave di audit è una variabile d'ambiente da Secret**, non un file montato: il server
  rifiuta un file di chiave leggibile dal gruppo, e Kubernetes aggiunge la lettura di gruppo ai
  file dei Secret quando c'è `fsGroup` (che il PVC richiede).
- **NetworkPolicy di default:** ingresso solo da un namespace `ingress-nginx`; uscita solo verso
  il DNS. Apri `networkPolicy.egress.https` per i provider di modelli live e aggiungi una regola
  in `networkPolicy.egress.extra` per il collector OTLP. Un CNI che non applica le NetworkPolicy
  le ignora.
- **Il pod non termina TLS.** Lo fa l'ingress (o una service mesh); il server funziona allora in
  "modalità remota" (HSTS, cookie Secure, `X-Forwarded-*` fidati solo da loopback).

### OpenTelemetry

Spento di default (l'immagine mette i tre exporter a `none`). Con `otel.enabled=true` e
`otel.endpoint=http://collector:4318` il chart imposta le variabili `OTEL_*` standard e
l'immagine parte tramite `opentelemetry-instrument` ([observability.md](observability.md)).
Gli header dell'exporter vengono da un Secret esistente (`otel.headersSecret`), mai dai values.

## Cosa controlla la CI

`.github/workflows/prod-image.yml` gira sulle pull request e sui push a `main` che toccano
immagine, chart, sorgenti o workflow, e **non richiede Docker su nessun PC di sviluppo**:

1. **image**: build buildx (senza push); etichette; utente `10001`, niente pip/apt/bash; avvio
   **in sola lettura, senza capability, no-new-privileges**; `curl /healthz`; l'`HEALTHCHECK`
   dell'immagine diventa healthy; una chiamata API dà 401 senza token e funziona con; un `Host`
   estraneo dà 400; il log del container non contiene né il token né la chiave; **SBOM** (SPDX,
   syft); scansione **Trivy** dell'SBOM, che fallisce su **CRITICAL** (solo vulnerabilità con
   correzione; HIGH viene stampato, non imposto).
2. **chart**: `helm lint --strict`; `helm template` per sei set di valori, ciascuno validato con
   `kubeconform -strict` su Kubernetes 1.30; il chart rifiuta il secret mancante, Postgres e OTel
   senza endpoint; il pod renderizzato mantiene la postura di sicurezza e non contiene Secret.
3. **cluster**: l'immagine costruita è caricata in un cluster **kind**, il chart installato con
   `--wait`; il pod deve diventare Ready, essere blindato, servire `/healthz` e rispondere a una
   chiamata autenticata via port-forward, e sopravvivere a un `rollout restart`.
4. **publish** (solo tag `v*`): vedi sotto.

Tutte le action di terzi sono fissate a SHA di commit; kubeconform è fissato per versione e SHA-256.

## Pubblicazione (documentata, non attivata)

Su un tag `v<versione>` (la versione deve coincidere con `src/magister/__init__.py`) il job
`publish`, a tre job verdi, costruisce e pubblica
`ghcr.io/viciuslio/magister-control-room:<versione>` con SBOM e attestazione di provenienza,
**firma l'immagine per digest con cosign keyless** (l'identità è il token OIDC del workflow;
non esiste nessuna chiave), poi impacchetta e pubblica il chart su
`oci://ghcr.io/viciuslio/charts` e lo firma. Verifica con:

```bash
cosign verify ghcr.io/viciuslio/magister-control-room@sha256:<digest> \
  --certificate-identity-regexp '^https://github.com/ViciusLio/Magister/' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

**Questo percorso non è mai stato eseguito.** Prima del primo tag: verifica che i pacchetti GHCR
siano consentiti per il repository, decidi la politica dei tag con il processo di rilascio
([releasing.md](releasing.md)) e metti in conto piccole correzioni alla prima esecuzione vera
(visibilità del pacchetto, nome del repository del chart).

## Cosa manca ancora

Stato onesto, in ordine decrescente di importanza per un deploy vero:

- **Store PostgreSQL.** Il database di audit è SQLite su un volume, un solo scrittore, niente
  HA. Il chart ha un interruttore `database.type` che accetta solo `sqlite`; il DSN Postgres
  (da Secret) è progettato e **non implementato**. Il lavoro è in una PR separata.
- **OIDC / SSO.** L'identità è una lista statica di persone con digest dei token in un file di
  config. Nessun login sul tuo identity provider, nessuna mappatura dei gruppi, nessuna rotazione
  dei token senza modificare il Secret e riavviare. PR separata; i moduli SSO sono lavoro oltre
  il confine enterprise ([AGENTS.md](../AGENTS.md)).
- **Segreti da un vault.** Il chart consuma Secret Kubernetes; riempirli da un vault (External
  Secrets, driver CSI) spetta al tuo cluster e qui non è impacchettato. PR separata.
- **Stato dei run in memoria.** Un riavvio interrompe i run in corso; nessuna scala orizzontale.
- **Le dipendenze non sono bloccate per hash.** Le wheel di Magister sono costruite dal tag, ma
  le loro dipendenze vengono risolte da PyPI al momento della build. L'SBOM registra cosa è stato
  risolto e la scansione lo controlla, ma due build dello stesso commit possono differire. Un
  file dei requisiti bloccato per hash è lavoro futuro.
- **Non è distroless.** Il runtime è Debian slim senza pip, apt e bash, ma con `dash` e le
  librerie della base; Trivy continuerà a trovare problemi Debian senza correzione (HIGH e sotto).
- **Una sola architettura testata.** La CI costruisce e avvia solo `linux/amd64`.
- **Mai provato su un cluster vero.** kind è uno smoke test, non una prova per il tuo cloud, il
  tuo ingress controller o il tuo CNI. L'applicazione delle NetworkPolicy dipende dal CNI.
- **Nessuna procedura di backup/ripristino** del database di audit; per ora, snapshot del PVC.
- **Non è un audit di sicurezza.** Il comportamento di gate e audit è quello del motore; questo
  packaging aggiunge isolamento, non nuove garanzie. Niente di qui è un parere legale né una
  dichiarazione di conformità all'AI Act.
