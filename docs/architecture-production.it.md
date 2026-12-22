# Architettura di produzione obiettivo

*English: [architecture-production.md](architecture-production.md)*

Stato: obiettivo, non costruito. Scritto il 2026-12-17 su `main` a `404f39d`. Il principio è del
proprietario: **la beta gira su pezzi fatti in casa** (SQLite, variabili d'ambiente, il container
Codespace della demo), **la produzione ha già nell'architettura tutti i servizi che sappiamo le
serviranno**. Questa pagina nomina quei servizi e l'interfaccia di Magister a cui ciascuno si
collega. Dice anche chiaramente dove quell'interfaccia non esiste ancora.

Collegati: [prontezza per la produzione](production-readiness.it.md) (la checklist con i criteri
di accettazione) e l'[ADR 0019](adr/0019-beta-to-production-compatibility-rules.md) (Accepted, in
inglese; la regola 7 definisce quando un'interfaccia conta come intercambiabile). Come scorre una
run dentro il motore è in [architecture](architecture.md).

## Diagramma

Che cosa c'è e che cosa manca, al 22/12/2026
([file draw.io](images/architecture/magister-architettura.drawio), terza pagina):

![Architettura di produzione: componenti esistenti, parziali e mancanti](images/architecture/3-produzione-obiettivo.png)

```mermaid
flowchart LR
  subgraph people["Persone"]
    browser["Validator, manager, architect<br/>(browser)"]
  end
  subgraph edge["Bordo"]
    proxy["Proxy TLS / ingress"]
    idp["Identity provider<br/>(OIDC)"]
  end
  subgraph cluster["Kubernetes (chart Helm, immagine firmata)"]
    room["Repliche della Control Room<br/>magister serve"]
    workers["Worker delle stazioni"]
    jobs["Job dei controlli<br/>(un container per run,<br/>niente rete, niente segreti)"]
    otelcol["Collector OpenTelemetry"]
  end
  subgraph data["Servizi gestiti"]
    pg[("Postgres<br/>audit, stato delle run,<br/>registro della spesa, sessioni")]
    vault["Secret manager<br/>(chiavi dei fornitori, chiave dell'audit)"]
    kms["Chiave di firma<br/>(KMS / HSM)"]
    worm[("Archiviazione immutabile<br/>teste di catena ancorate")]
    obs["Backend di tracce,<br/>metriche e log"]
  end
  subgraph outside["Sistemi esterni"]
    llm["Fornitori di modelli"]
    mcp["Server MCP<br/>(host Git, issue tracker, ...)"]
  end
  browser --> proxy --> room
  room -. login .-> idp
  room --> pg
  workers --> pg
  room --> workers
  workers --> jobs
  workers --> llm
  workers --> mcp
  room -. chiavi .-> vault
  workers -. chiavi .-> vault
  workers -. firma teste .-> kms
  workers -. ancora teste .-> worm
  room --> otelcol
  workers --> otelcol
  otelcol --> obs
```

Di questo diagramma oggi esistono `magister serve` come processo unico, gli adapter dei
fornitori di modelli e, nella demo, un collector OpenTelemetry con Jaeger (`deploy/compose.yaml`).
Il riquadro del cluster esiste come chart Helm a replica singola con un'immagine di produzione,
costruiti e installati in kind solo dalla CI ([deploy in produzione](deploy-production.it.md)).

## Come leggere lo stato

- **pronta**: esiste un Protocol (o uno standard aperto) e almeno due implementazioni passano
  un'unica suite di contratto che gira su ogni implementazione, oppure un'implementazione più un
  fake di conformità che non è l'implementazione di riferimento (ADR 0019, regola 7).
- **parziale**: nel codice c'è un punto di aggancio (un Protocol, una mappa, un callable), ma
  manca la suite di contratto, c'è una sola implementazione, oppure gli host cablano
  l'implementazione della beta.
- **interfaccia mancante**: il codice chiama direttamente il meccanismo della beta. Per collegare
  il servizio di produzione bisogna prima aggiungere l'interfaccia.

Le distanze seguono la checklist: piccola, media o grande, con una ragione in una riga e senza
stime in giorni.

## I bisogni, uno per uno

### 1. Stato delle run

- **Beta**: in memoria nel motore per default; un riavvio perde le run in corso (threat model
  punto 4). Dalla PR #18 (ADR 0013, Accepted) l'opzione `persist_runs` della Control Room lo salva
  attraverso `RunStateStore` in un archivio SQLite nel file dell'audit.
- **Servizio di produzione**: Postgres, condiviso da tutte le repliche, con un lease per run
  (area 2 della checklist).
- **Interfaccia**: `RunStateStore`, `src/magister/state.py:37` (`MemoryRunStateStore`,
  `SqliteRunStateStore`).
- **Stato**: parziale: due implementazioni passano un'unica suite di contratto
  (`tests/contracts/test_run_state_store.py`); nessun archivio condiviso di produzione.
- **Distanza**: media. Il Protocol è progettato; restano un'implementazione Postgres (aggiunta alla
  suite) e i lease per l'esecuzione su più repliche.

### 2. Archivio dell'audit

- **Beta**: SQLite con trigger append-only (`SqliteAuditStore`, `src/magister/audit.py:102`).
- **Servizio di produzione**: Postgres (ADR 0002). Il ruolo proprietario esegue
  `PostgresAuditStore.migrate` come passo di deploy (tutto il DDL). L'applicazione apre
  l'archivio con un ruolo che ha solo `USAGE` sullo schema, `SELECT, INSERT` su `audit` e
  `SELECT` su `magister_schema`. L'apertura non esegue DDL; controlla la versione dello schema e
  le protezioni.
- **Interfaccia**: `AuditStore`, `src/magister/audit.py:63`. La suite di contratto è
  `tests/contracts/test_audit_store.py`. Gira sull'archivio in memoria, su SQLite e su Postgres
  (`src/magister/postgres.py`, sperimentale, extra `magister[postgres]`). La CI esegue i casi
  Postgres in `.github/workflows/store-contracts.yml` su Postgres 14 e 17, aprendo l'archivio
  con un ruolo così ristretto. Una violazione di sequenza è `AuditIntegrityError` in ogni backend.
- **Che cosa le protezioni Postgres fermano, e che cosa rilevano soltanto**: i trigger rifiutano
  UPDATE, DELETE, TRUNCATE e INSERT fuori sequenza. Sono `ENABLE ALWAYS`, quindi
  `session_replication_role = replica` non li spegne. Il ruolo applicativo non può modificarli né
  eliminarli. Il proprietario (o un superuser) può ancora disattivare o eliminare un trigger,
  sostituire una funzione di protezione, o aggiungere un trigger, una regola o la row-level
  security. Questi casi sono **rilevati**: l'apertura dell'archivio, o `verify_guards()` in
  qualunque momento, li rifiuta. **Non sono impediti**, e una modifica fatta e annullata tra due
  controlli non si vede. `OVERRIDING SYSTEM VALUE` non si applica (non ci sono colonne identity).
  Un superuser che modifica righe e ripristina le protezioni è scoperto solo da teste firmate e
  ancorate all'esterno (bisogno 7).
- **Stato**: l'interfaccia è **pronta** (tre implementazioni passano un'unica suite). Manca la
  scelta: la CLI (`src/magister/cli.py:97`) e la Control Room (`src/magister/server/app.py:544`)
  costruiscono direttamente `SqliteAuditStore`, e non c'è una chiave di configurazione per
  scegliere Postgres (il `database.type` del chart Helm rifiuta tutto tranne `sqlite`).
  L'archivio SQLite non ha ancora una versione di schema.
- **Distanza**: piccola. Una sezione per l'archivio nella configurazione del server e nella CLI,
  la versione di schema per SQLite, e dichiarare stabile l'archivio Postgres.

### 3. Registro della spesa

- **Beta**: tabelle SQLite accanto all'audit (`SqliteLedgerStore`,
  `src/magister/live/ledger.py:195`). Il recupero dopo un crash si basa su `flock` POSIX su un
  filesystem locale.
- **Servizio di produzione**: Postgres, una transazione per prenotazione, condiviso da tutte le
  repliche. Il recupero usa il database (lease o advisory lock), non i lock su file.
- **Interfaccia**: `Ledger` (per fornitore), `src/magister/live/ledger.py:63`. L'archivio
  sottostante (`SqliteLedgerStore`) è una classe concreta senza Protocol.
- **Stato**: parziale. `Ledger` è sotto contratto (`SpendLedger`, `SqliteSpendLedger`,
  `tests/contracts/test_ledger.py`): le stesse regole dentro un processo. Il lock tra processi
  e il recupero delle prenotazioni lasciate aperte da un processo terminato sono solo di
  SQLite, e l'archivio non è sotto contratto.
- **Distanza**: media. Bisogna estrarre un Protocol per l'archivio e riprogettare il recupero senza
  `flock`. Poi servono un'implementazione Postgres e una suite di contratto che includa i casi di
  concorrenza e di crash già provati per SQLite (`tests/test_spend_ledger.py`).

### 4. Identità

- **Beta**: token bearer salvati come digest SHA-256 nella configurazione del server
  (`TokenDirectory`, `src/magister/server/config.py:187`). Le sessioni cookie per le persone sono
  in memoria (`SessionStore`, `src/magister/server/auth.py:33`).
- **Servizio di produzione**: l'identity provider OIDC dell'organizzazione per le persone;
  workload identity o token di breve durata per agenti e sistemi.
- **Interfaccia**: il motore controlla i principal su `directory: Mapping[str, Principal]`
  (`src/magister/engine.py:470`), e per il motore questo aggancio basta. L'autenticatore della
  Control Room (`TokenDirectory.lookup`) e l'archivio delle sessioni sono classi concrete.
- **Stato**: parziale. Il lato del motore va bene. Sul lato del server non c'è un Protocol per
  l'autenticatore né per l'archivio delle sessioni, e le sessioni non si possono condividere tra
  repliche.
- **Distanza**: media. Due Protocol piccoli, un autenticatore OIDC e un archivio delle sessioni
  condiviso.

### 5. Segreti

- **Beta**: variabili d'ambiente o file di proprietà con `chmod 600`. Le chiavi dei fornitori
  vengono risolte dall'ambiente in `resolve(config, env)`, `src/magister/live/config.py:306`, e
  avvolte in `Secret` (`src/magister/live/config.py:41`). La chiave dell'audit arriva da
  `MAGISTER_AUDIT_KEY` o da un file (`load_audit_key`, `src/magister/server/config.py:204`).
- **Servizio di produzione**: un secret manager (Vault, un secret manager cloud, o i Secret di
  Kubernetes montati con un driver CSI), con rotazione.
- **Interfaccia**: nessuna. `resolve` riceve una mappa `env`, che un secret manager potrebbe
  riempire una volta all'avvio. Non ci sono un fornitore di segreti per nome, né un aggiornamento
  delle chiavi, né un identificativo di chiave.
- **Stato**: interfaccia mancante.
- **Distanza**: media. Un Protocol per il fornitore (lettura per nome, con identificativo di
  chiave) e un'implementazione da ambiente e file che mantiene il comportamento di oggi. Poi un
  fornitore esterno, e gli identificativi di chiave nei record di audit, perché una chiave ruotata
  lasci verificabili le catene vecchie.

### 6. Isolamento dei controlli

- **Beta**: i controlli SDLC eseguono codice scritto dal modello e approvato come utente del
  motore, in un sottoprocesso con rlimit (`run_check`, `packs/sdlc/src/magister_sdlc/checks.py:119`).
  Il pack dice che questo non è un confine di isolamento. La PR #19 (ADR 0014, Accepted) ha aggiunto
  su Linux un utente di sistema separato e dimostrato. Il container Codespace della demo isola la
  demo dalla macchina di chi presenta, non una run dal motore.
- **Servizio di produzione**: un container di breve durata per ogni run di controllo, per esempio
  un Job Kubernetes con un runtime isolato (gVisor o Kata). Non ha rete, token di service account
  né segreti, riceve una copia in sola lettura degli input e restituisce il risultato solo
  dall'output del job.
- **Interfaccia**: nessuna nel core. Dentro il pack SDLC il confine è un insieme chiuso
  (`SeparateUser | NoBoundary`, `packs/sdlc/src/magister_sdlc/isolation.py`), e l'handler accetta solo il nome `separate_user`.
- **Stato**: interfaccia mancante.
- **Distanza**: grande. Serve un Protocol di isolamento nel core (prepara, esegui, dimostra).
  L'utente separato e un Job Kubernetes ne diventano due implementazioni, con lo stesso
  autotest. Ogni pack che esegue codice non fidato deve passare a questo Protocol. L'ADR 0012
  (PR #13, Accepted) decide un confine di worker versionato e indipendente dal linguaggio per gli
  handler dei pack; non è ancora costruito.

### 7. Integrità dell'audit

- **Beta**: catena SHA-256 per run, sigillata alla chiusura, HMAC opzionale per record
  (`compute_mac`, `src/magister/audit.py:175`). Verifica contro una testa conservata altrove
  dall'operatore (`--expect-head`). Niente firma, niente ancoraggio (threat model punto 3).
- **Servizio di produzione**: firme Ed25519 sulle teste di catena, con la chiave in un KMS o in un
  HSM. Le teste vengono ancorate a intervalli regolari in un'archiviazione immutabile (object
  storage con blocco di conservazione in modalità compliance, oppure un registro di trasparenza).
- **Interfaccia**: nessuna. La chiave HMAC è un argomento del costruttore (`audit_key: bytes`). Non
  c'è un Protocol per la firma o per l'ancoraggio, né un registro di quale chiave ha firmato che
  cosa.
- **Stato**: interfaccia mancante.
- **Distanza**: grande. Servono un Protocol per la firma e uno per l'ancora, un cambio di formato
  per le teste firmate (con versione di formato, regola 1 dell'ADR 0019), e un verificatore che
  controlli contro l'ancora.

### 8. Telemetria

- **Beta**: solo l'API OpenTelemetry (`src/magister/telemetry.py`). L'host sceglie SDK ed
  exporter. Lo stack della demo usa un collector e Jaeger (`deploy/compose.yaml`,
  `deploy/otel-collector.yaml`).
- **Servizio di produzione**: un collector OpenTelemetry nel cluster che esporta verso il backend
  di tracce, metriche e log dell'organizzazione.
- **Interfaccia**: l'API OpenTelemetry, uno standard aperto. Qualunque backend con un ricevitore
  OTLP si collega senza cambiare codice.
- **Stato**: pronta per il collegamento. Manca il contenuto: SLO, allarmi, una sonda di
  prontezza che controlli il database (`/healthz` risponde sempre `ok`), span e metriche per le
  linee live (area 9 della checklist).
- **Distanza**: piccola per il collegamento. Il lavoro sugli SLO è nell'area 9 della checklist
  (media).

### 9. Connettori

- **Beta**: gli strumenti sono callable Python (`Handler`, `src/magister/engine.py:111`). Ciascuno
  dichiara un `side_effect` nella linea (`src/magister/line.py:26`). I pack simulano host Git e
  issue tracker con cartelle locali inbox e outbox.
- **Servizio di produzione**: server MCP per ogni sistema esterno (host Git, issue tracker,
  catalogo, ...), ciascuno con le sue credenziali (bisogno 5) ed effetti dichiarati.
- **Interfaccia**: mancante. `Handler` è un aggancio a funzione, non un contratto di connettore.
  Non ci sono un client MCP, un'identità per connettore né una chiave di idempotenza.
- **Stato**: interfaccia mancante.
- **Distanza**: grande. Servono un client MCP nel core e un contratto di connettore: effetto
  fissato dalla configurazione e non dall'autore della linea, scritture idempotenti, un record di
  audit per chiamata. Poi i pack devono passare dalle cartelle outbox ai connettori.
- **Progetto**: [ADR 0031](adr/0031-connector-contract.md), accettato, non ancora implementato. Prima il
  contratto, poi un adattatore per cartelle; MCP più avanti, come uno degli adattatori.

### 10. Distribuzione

- **Beta**: installazione dal repository (`git clone`, `pip install -e .` e i pack in
  `packs/*`), oppure nel Codespace o nel devcontainer. `.github/workflows/release.yml` è pronto
  a pubblicare le wheel su PyPI (Trusted Publishing, attestazioni PEP 740), ma non è pubblicato
  nulla: il proprietario ha deciso il 17-12-2026 di non pubblicare su PyPI per ora. Un devcontainer per la demo in Codespace (`.devcontainer/`).
  Un'immagine demo e uno stack Compose (`deploy/Dockerfile`, `deploy/compose.yaml`).
  Un'immagine di produzione (`deploy/prod/Dockerfile`) e un chart Helm a replica singola
  (`deploy/helm/magister/`), costruiti, analizzati (SBOM SPDX, Trivy) e installati in kind da
  `.github/workflows/prod-image.yml`.
- **Servizio di produzione**: un'immagine di produzione firmata, costruita dalle wheel
  rilasciate, con SBOM, più un chart Helm. Entrambi costruiti e provati in CI (regola 5 dell'ADR
  0019) e pubblicati solo a una release.
- **Interfaccia**: non applicabile (pacchettizzazione).
- **Stato**: parziale. Immagine, chart, SBOM e scansione esistono e girano in CI. La firma
  keyless con cosign e la pubblicazione su GHCR sono scritte per i tag `v*` e non sono mai state
  eseguite. Le dipendenze non sono bloccate con hash. Il chart è a replica singola, solo SQLite,
  e non ha mai girato su un cluster reale.
- **Distanza**: piccola per la pacchettizzazione (eseguire la firma una volta su un tag, aggiungere
  un lock file). Più di una replica dipende dai bisogni 1, 3 e 4, non dalla pacchettizzazione.

## Altri due bisogni che l'elenco non nominava

| Bisogno | Beta | Servizio di produzione | Interfaccia | Stato | Distanza |
|---|---|---|---|---|---|
| Fornitori di modelli | Adapter compatibile OpenAI e Anthropic, simulatore (ADR 0007) | Gli stessi fornitori, tramite un proxy in uscita | `LLMAdapter`, `src/magister/llm.py:30` | parziale: tre implementazioni, nessuna suite di contratto comune (i test degli adapter girano contro un server finto locale) | piccola: trasformare i test esistenti con il server finto in una suite di contratto |
| Sessioni e rate limit | In memoria (`SessionStore`, `src/magister/server/auth.py:33`; `FailureLimiter`, `:87`) | Postgres o una cache condivisa | nessuna | interfaccia mancante | media: serve prima di una seconda replica (area 2 della checklist) |

## Che cosa ne segue

- **Pronti oggi**: l'interfaccia dell'archivio dell'audit e il collegamento della telemetria.
- **Parziali**: stato delle run, registro della spesa, identità, fornitori di
  modelli, distribuzione (immagine e chart esistono; firma non ancora eseguita, replica singola).
- **Interfaccia mancante**: segreti, isolamento dei controlli, integrità dell'audit, connettori,
  sessioni.

Le regole dell'ADR 0019 valgono per ciascuno di questi quando verrà scritto: prima un Protocol, con
il meccanismo della beta come prima implementazione, poi una suite di contratto, poi
l'implementazione di produzione in CI. Ogni modifica aggiorna la riga corrispondente qui e nella
checklist.
