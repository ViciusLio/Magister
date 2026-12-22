# Checklist di prontezza per la produzione

*English: [production-readiness.md](production-readiness.md)*

Stato: documento vivo, scritto la prima volta il 2026-12-17 su `main` a `afbeb7f`, aggiornato lo
stesso giorno su `main` a `404f39d` (unite le PR #15, #16, #17, #22, #23, #24, #30, #31). Le regole che
tengono economico il passaggio da beta a produzione sono
nell'[ADR 0019](adr/0019-beta-to-production-compatibility-rules.md) (Accepted il 2026-12-17: valgono
dalla 0.1.0b1; in inglese). I
servizi che servono alla produzione, e l'interfaccia a cui ciascuno si collega, sono
nell'[architettura di produzione](architecture-production.it.md).

**La beta (0.1.0b1) non è pronta per la produzione.** Questa pagina dice perché, area per area, e
che cosa renderebbe pronta ciascuna area. "Pronto per la produzione" vuol dire che ogni criterio di
accettazione qui sotto è soddisfatto e verificato, non che il sistema sembri solido. Fino ad
allora, leggere le [garanzie](guarantees.md) e il [threat model](security/threat-model.md) prima di
qualunque uso con dati reali, soldi reali o persone reali.

## Come leggere questa pagina

Per ogni area:

- **Beta oggi**: che cosa fa il codice su `main`, con il file o l'ADR che lo mostra. Il lavoro in
  una pull request aperta è indicato con il suo numero e non è su `main` finché non viene unito.
- **Requisito di produzione**: che cosa serve a un'installazione in produzione.
- **Criterio di accettazione**: una verifica che qualcuno diverso dall'autore può eseguire o
  leggere. Un'area è fatta quando il suo criterio passa, non quando il codice esiste.
- **Distanza**: piccola (una modifica mirata, nessun nuovo design), media (un design esiste o è
  semplice; più modifiche), grande (serve una decisione di design, un ADR, o lavoro fuori
  dall'ingegneria come una revisione legale o un test esterno). La ragione è in una riga. Nessuna
  stima in giorni: nessuno ha misurato a che velocità questo progetto consegna lavoro di ciascuna
  dimensione.

Una distanza non si riduce perché c'è una pull request aperta. Cambia quando quella pull request è
unita e il suo criterio è verificato.

## Riepilogo

| # | Area | Distanza |
|---|---|---|
| 1 | Stato e archiviazione | grande |
| 2 | Alta disponibilità e scalabilità | grande |
| 3 | Isolamento e identità degli agenti | grande |
| 4 | Autenticazione e autorizzazione | media |
| 5 | Segreti | media |
| 6 | Integrità dell'audit: firma, ancoraggio, conservazione, oscuramento | grande |
| 7 | Fornitori di modelli | media |
| 8 | Connettori e MCP | grande |
| 9 | Osservabilità e SLO | media |
| 10 | Backup e ripristino | media |
| 11 | Catena di fornitura: SBOM, versioni bloccate, firma, immagini | media |
| 12 | Test di sicurezza | media |
| 13 | Protezione dei dati e AI Act, per pack | grande |
| 14 | Aggiornamento e migrazione | media |
| 15 | Politica di supporto | piccola |

## 1. Stato e archiviazione

- **Beta oggi**: la catena di audit è in SQLite (`src/magister/audit.py`, `SqliteAuditStore`)
  dietro un Protocol `AuditStore` (`audit.py`, `class AuditStore`). Il registro della spesa per
  fornitore è un secondo insieme di tabelle SQLite (`src/magister/live/ledger.py`, `_SCHEMA`)
  dietro un Protocol `Ledger`. Lo stato delle esecuzioni e l'Andon globale sono in memoria per
  default ([garanzie](guarantees.md), "Not enforced today" 4); dalla PR #18 (ADR 0013, Accepted)
  l'opzione `persist_runs` della Control Room li salva attraverso un Protocol `RunStateStore`
  (archivi in memoria e SQLite) come documento versionato (`STATE_FORMAT = 1`). Le tabelle sono create con `CREATE TABLE IF NOT EXISTS` e non hanno una
  versione di schema; un `AuditRecord` non ha un campo di formato (`audit.py`,
  `class AuditRecord`); i campi dei record che FinOps legge sono elencati come contratto in
  [FinOps](finops.md#record-contract). L'ADR 0002 indica Postgres come backend di produzione. Una
  suite di contratto per `AuditStore` (`tests/contracts/test_audit_store.py`, regola 7
  dell'ADR 0019) passa sull'archivio in memoria, su SQLite e su un `PostgresAuditStore`
  sperimentale (`src/magister/postgres.py`, extra `magister[postgres]`, con una tabella della
  versione di schema), quest'ultimo solo in CI (`.github/workflows/store-contracts.yml`, Postgres
  14 e 17). Nessun host può ancora sceglierlo: la CLI e la Control Room costruiscono
  direttamente `SqliteAuditStore`. Stato delle run e registro della spesa hanno ciascuno una
  suite di contratto su memoria e SQLite (`tests/contracts/`), ma nessun archivio Postgres.
- **Requisito di produzione**: un database da server (Postgres, come deciso dall'ADR 0002) per
  audit, registro della spesa e stato delle esecuzioni, ciascuno dietro il suo Protocol; ogni
  formato archiviato ha una versione; i cambi di schema passano da migrazioni numerate, in avanti
  e testate.
- **Criterio di accettazione**: (a) tutta la suite passa con gli archivi Postgres e con quelli
  SQLite, dagli stessi test di Protocol; (b) ogni archivio dichiara una versione di schema e
  `magister` rifiuta di partire su una versione sconosciuta o più recente con un messaggio chiaro;
  (c) un test di migrazione apre un database scritto dalla minor release precedente, lo aggiorna,
  e le catene che contiene passano ancora `magister audit verify --require-sealed`.
- **Distanza**: grande. L'interfaccia dell'archivio di audit è dimostrata (criterio (a)
  soddisfatto solo per l'audit), ma registro della spesa e stato delle run non hanno un secondo
  backend, gli archivi SQLite non hanno versioni di schema, manca uno strumento di migrazione, e il
  formato dell'audit è definito solo dal codice Python (PR #13, ADR 0012, "Impact on the audit
  format").

## 2. Alta disponibilità e scalabilità

- **Beta oggi**: un solo processo Control Room per database (ADR 0006; ADR 0013 della PR #18,
  "One process per database", non rilevato). Sessioni e contatori di rate limit sono in memoria
  ([threat model](security/threat-model.md) punto 8). Le stazioni live girano nel thread della
  richiesta (ROADMAP, "background execution of live stations"). Il recupero del registro della
  spesa dopo un crash si basa su `flock` POSIX su un filesystem locale (threat model punto 7).
  Un'immagine di produzione (`deploy/prod/Dockerfile`) e un chart Helm
  (`deploy/helm/magister/`) sono costruiti e installati dalla CI in un cluster kind
  (`.github/workflows/prod-image.yml`), vedi [deploy in produzione](deploy-production.it.md). Il
  chart è un Deployment a replica singola (`Recreate`) su un volume, e il suo `database.type`
  accetta solo `sqlite`.
- **Requisito di produzione**: più di una replica del server senza doppia esecuzione di una run;
  il lavoro delle stazioni in worker separati dal processo web; sessioni e rate limit condivisi;
  un comportamento documentato quando il database non è raggiungibile; un'immagine container e un
  chart Helm costruiti e testati in CI.
- **Criterio di accettazione**: (a) un test con due processi server su un database mostra che
  ogni run è eseguita da uno solo dei due (un lease o un lock nell'archivio) e che le run di un
  processo ucciso vengono riprese; (b) immagine e chart sono costruiti in CI a ogni pull request e
  un test di installazione del chart (per esempio in kind) raggiunge l'API (soddisfatto per una
  replica: `prod-image.yml` installa il chart in kind e chiama `/api/v1/lines` autenticato);
  (c) una capacità documentata e misurata (run, persone, chiamate live) per una replica.
- **Distanza**: grande. Serve una decisione su lease e worker (un ADR) sopra lo stato persistente;
  oggi non c'è nulla per più processi.

## 3. Isolamento e identità degli agenti

- **Beta oggi**: gli handler sono codice fidato nel processo del motore (threat model punto 1).
  `side_effect` è dichiarato dall'autore della linea (punto 9). Il pack SDLC esegue codice scritto
  dal modello e approvato come utente del motore (punto 12, ADR 0011, Proposed); la PR #19
  (ADR 0014, Accepted) ha aggiunto su Linux un confine dimostrato con un utente di sistema separato, e
  senza di esso i modelli live restano rifiutati. Gli agenti sono principal di tipo `agent`
  (`src/magister/principals.py`) che non possono decidere ai gate; non c'è una credenziale per
  agente verso i sistemi esterni.
- **Requisito di produzione**: strumenti non fidati e codice scritto dal modello girano fuori
  processo dietro un fornitore di isolamento (container, gVisor o VM) scelto da configurazione;
  ogni agente agisce verso i sistemi esterni con una sua identità a privilegi minimi; il confine è
  dimostrato all'avvio, come fa la PR #19 per l'utente separato.
- **Criterio di accettazione**: (a) i punti 1 e 12 del threat model passano da "non garantito" a
  "garantito quando è configurato il fornitore X", con le sonde d'attacco della revisione SDLC
  rieseguite contro quel fornitore e fallite; (b) un'interfaccia per i fornitori di isolamento con
  almeno due implementazioni (utente separato, container) e lo stesso autotest; (c) i record di
  audit indicano il fornitore e l'identità usati da ogni chiamata a uno strumento.
- **Distanza**: grande. Il confine di processo è progettato per pack (PR #19), non come fornitore
  del core; l'ADR 0012 (PR #13, Accepted) decide un confine di processo versionato e
  indipendente dal linguaggio per gli handler dei pack (worker), il cui output non è fidato;
  non è ancora costruito.

## 4. Autenticazione e autorizzazione

- **Beta oggi**: la Control Room autentica con token bearer salvati come digest SHA-256, e con
  sessioni cookie con CSRF per le persone (ADR 0006, `src/magister/server/auth.py`). Il motore
  controlla i ruoli su una directory di principal quando l'host la fornisce. Ogni principal
  autenticato, compresi i token degli agenti, può leggere ogni run (threat model punto 8). Niente
  OIDC/SSO ([garanzie](guarantees.md), "Not enforced today" 2). Avviare una run a pagamento
  richiede `start_live_run` (manager, architect).
- **Requisito di produzione**: le persone entrano tramite l'identity provider
  dell'organizzazione (OIDC); permessi di lettura per ruolo e per linea; emissione, scadenza e
  revoca dei token senza modificare un file di configurazione.
- **Criterio di accettazione**: (a) un test di login OIDC contro un identity provider di prova
  mappa i gruppi sui ruoli di Magister; (b) i test mostrano che un token di agente e un validator
  senza accesso a una linea ricevono 403 sulle run di quella linea; (c) un token revocato è
  rifiutato entro un tempo dichiarato.
- **Distanza**: media. Il modello dei ruoli e i controlli del motore esistono; OIDC e i permessi
  di lettura per linea si aggiungono dietro lo strato di autenticazione esistente.

## 5. Segreti

- **Beta oggi**: le chiavi dei fornitori arrivano da variabili d'ambiente o da un file di
  proprietà con `chmod 600`, e restano fuori da log, record, errori, telemetria e `repr`
  (ADR 0007, threat model punto 7, `redact` in `src/magister/live/adapters.py`). La chiave HMAC
  dell'audit arriva da una variabile d'ambiente o da un file (`src/magister/server/config.py`,
  `load_audit_key`). Chi può leggere l'ambiente del processo ha le chiavi. Nessuna integrazione con
  un secret manager, nessuna rotazione.
- **Requisito di produzione**: segreti letti tramite un fornitore intercambiabile (ambiente e file
  per lo sviluppo; un secret manager come Vault o un KMS cloud in produzione); rotazione delle
  chiavi dei fornitori senza riavvio; rotazione della chiave dell'audit che lascia verificabili le
  catene vecchie.
- **Criterio di accettazione**: (a) un'interfaccia per i fornitori di segreti con un fornitore da
  ambiente e uno esterno, coperta dai test di fuga esistenti (`tests/live/`); (b) una rotazione
  della chiave dell'audit documentata e testata: le catene scritte prima e dopo si verificano con
  i loro identificativi di chiave; (c) nessun valore segreto compare nei log, nei file di database
  o nella telemetria di un'esecuzione completa dei test (i test di fuga esistenti, estesi al nuovo
  fornitore).
- **Distanza**: media. L'oscuramento è solido e testato; mancano l'interfaccia del fornitore e gli
  identificativi di chiave per la rotazione.

## 6. Integrità dell'audit: firma, ancoraggio, conservazione e oscuramento

- **Beta oggi**: catena SHA-256 per run, sigillata alla chiusura, trigger SQLite append-only, HMAC
  opzionale per record, `--expect-head` e `--require-sealed` ([audit](audit.md), ADR 0002). Il
  troncamento o la riscrittura da parte di chi ha accesso in scrittura richiede un'ancora esterna,
  non implementata (threat model punto 3). La firma Ed25519 delle teste di catena è pianificata
  (ROADMAP Fase 1). L'ADR 0002 ha deciso una conservazione dei payload di 90 giorni e un archivio
  separato dei payload con oscuramento, così la cancellazione non rompe la catena; nessuno dei due
  è implementato (ROADMAP, "payload retention and redaction"). I documenti di stato della PR #18
  contengono i payload degli artefatti delle run live nel database finché la run non finisce
  (ADR 0013, "Payloads at rest").
- **Requisito di produzione**: teste di catena firmate (Ed25519, chiave fuori dal database); teste
  ancorate fuori dal database (archiviazione WORM o un altro sistema) a intervalli regolari; un
  archivio dei payload con conservazione e oscuramento che lascia verificabile la catena di hash;
  una specifica scritta del formato dei record, perché un verificatore non debba leggere Python.
- **Criterio di accettazione**: (a) un test riscrive un'intera catena con pieno accesso al
  database e `magister audit verify` fallisce contro l'ancora; (b) un payload cancellato secondo
  la politica di conservazione lascia verificabile la sua catena, e la cancellazione è a sua volta
  un record; (c) un verificatore indipendente scritto dalla specifica del formato (in qualunque
  linguaggio) concorda con `audit verify` sul corpus di test.
- **Distanza**: grande. Tre funzionalità più una specifica di formato; la destinazione
  dell'ancora richiede una decisione.

## 7. Fornitori di modelli

- **Beta oggi**: adapter compatibile OpenAI e Anthropic nativo dietro `magister[live]`, controllo
  del budget sul caso peggiore prima di ogni chiamata, tetti per fornitore in un registro
  persistente (ADR 0007, ADR 0010 Proposed). Verificati solo contro un server finto locale (ROADMAP
  Fase 1). Niente streaming, niente tool calling, niente budget per periodo (ROADMAP). Il registro
  è per file: altro software che usa la stessa chiave non è conteggiato (garanzie 4).
- **Requisito di produzione**: ogni fornitore supportato provato davvero da un controllo di
  conformità mantenuto; budget per periodo; regole di failover tra fornitori dichiarate per linea;
  contabilità della spesa condivisa da tutte le repliche.
- **Criterio di accettazione**: (a) `magister models check` passa contro ogni fornitore indicato
  come supportato, eseguito da una persona e registrato a ogni release; (b) test dei budget per
  periodo (giorno, mese) compreso un riavvio; (c) il registro gira sul database di produzione e il
  test a due processi dell'area 2 mostra un totale unico condiviso.
- **Distanza**: media. Adapter e design del budget esistono; le prove con fornitori reali e i
  periodi sono aggiunte.

## 8. Connettori e MCP

- **Beta oggi**: un contratto per i connettori e un adattatore, una cartella locale, per i
  risultati approvati ([ADR 0031](adr/0031-connector-contract.md), [guida](save-results.it.md)).
  Per quella cartella soddisfa (b) e (c) qui sotto. Nessun supporto MCP e nessun sistema remoto.
  I pack agiscono sul
  mondo tramite cartelle locali (`outbox`, `inbox`) e repository di prova; il pack SDLC scrive un
  file di PR in una outbox, non su un vero host di codice (ADR 0011). Gli strumenti dichiarano da
  soli il proprio effetto (threat model punto 9).
- **Requisito di produzione**: connettori verso sistemi reali (server MCP e client nativi) con
  credenziali per connettore (area 5), effetti dichiarati dal connettore e controllati dal motore,
  scritture idempotenti, timeout e tentativi registrati nella catena di audit.
- **Criterio di accettazione**: (a) un client MCP nel core, testato contro un server MCP locale,
  con la classificazione `read`/`write`/`external` fissata da una configurazione che l'autore della
  linea non può sovrascrivere; (b) un connettore di scrittura chiamato due volte con lo stesso
  payload approvato produce un solo effetto; (c) ogni chiamata a un connettore è un record di audit
  con il connettore, l'identità usata e l'hash del payload.
- **Distanza**: grande. Mancano: sistemi remoti, lettura, cartelle di rete, un'identità
  applicativa, un client MCP, metriche e allarmi sulle scritture fallite, conservazione dei file
  salvati. Il `side_effect` degli altri strumenti è ancora dichiarato dall'autore della linea.

## 9. Osservabilità e SLO

- **Beta oggi**: solo l'API OpenTelemetry; span per stazione e per chiamata al modello e sei
  contatori (`src/magister/telemetry.py`, [osservabilità](observability.md)). Le linee live
  dell'ADR 0010 non aggiungono ancora span né metriche. Lo stack della demo ha
  un collector e Jaeger opzionali (`deploy/compose.yaml`). La Control Room ha `/healthz` (sempre
  `ok`: non controlla il database) e un `/metrics` autenticato (`src/magister/server/app.py`); il
  chart Helm usa `/healthz` per le sue sonde. Non sono definiti obiettivi di servizio, allarmi o
  dashboard.
- **Requisito di produzione**: SLO documentati (disponibilità della Control Room, latenza della
  pagina dei gate, tempo perché l'Andon abbia effetto, successo delle scritture di audit); metriche
  e allarmi che li misurano; endpoint di salute e di prontezza per l'orchestratore.
- **Criterio di accettazione**: (a) un documento SLO con ogni obiettivo legato a una metrica con
  nome; (b) una regola di allarme per obiettivo, testata iniettando il guasto (per esempio un
  database bloccato per le scritture di audit); (c) `/healthz` e `/readyz` che falliscono quando il
  database o un fornitore richiesto non è raggiungibile.
- **Distanza**: media. La base di telemetria esiste; obiettivi, allarmi e sonde sono da aggiungere.

## 10. Backup e ripristino

- **Beta oggi**: file SQLite su disco locale (audit, registro della spesa e, con `persist_runs`, stato
  delle run); `magister audit verify` controlla un database. Nessuna procedura documentata di
  backup, ripristino o prova di ripristino. Il recupero del registro presuppone un filesystem
  locale (`flock`).
- **Requisito di produzione**: backup documentato di ogni archivio (a caldo, coerente tra audit,
  registro e stato delle run), una procedura di ripristino, obiettivi dichiarati di punto e tempo
  di ripristino (RPO e RTO) e una prova di ripristino regolare.
- **Criterio di accettazione**: (a) una prova di ripristino scriptata in CI: backup durante una
  demo in corso, ripristino su un nuovo database, ogni catena si verifica contro la sua testa
  ancorata (area 6) e le run ripristinate riprendono o finiscono come fallite, mai proseguendo in
  silenzio da uno stato più vecchio; (b) il runbook indica RPO e RTO e come sono stati misurati.
- **Distanza**: media. Soprattutto procedura e test, una volta che esistono Postgres (area 1) e
  l'ancoraggio (area 6); il ripristino della PR #18 già rifiuta uno stato più indietro della sua
  catena.

## 11. Catena di fornitura: SBOM, versioni bloccate, firma, immagini

- **Beta oggi**: le dipendenze hanno solo limiti inferiori (`pyproject.toml`). Il workflow di
  release (`.github/workflows/release.yml`) è pronto a pubblicare su PyPI con Trusted Publishing e
  attestazioni PEP 740 (pronto, non pubblicato: il proprietario ha deciso il 17-12-2026 di non
  pubblicare per ora), ogni action bloccata a un commit SHA, e la CI controlla che i pack vincolino il core
  entro una minor. L'immagine di produzione (`deploy/prod/Dockerfile`) è costruita dalle wheel,
  blocca la base per digest e gira con un utente non root su un filesystem radice in sola
  lettura; la CI produce una SBOM SPDX, la analizza con Trivy e installa il chart in kind
  (`prod-image.yml`). La firma keyless con cosign e la pubblicazione su GHCR sono scritte per i
  tag `v*` ma non sono ancora state eseguite. Le dipendenze non sono bloccate con hash
  ([deploy in produzione](deploy-production.it.md)).
- **Requisito di produzione**: un lock file per l'immagine del server; una SBOM per release (wheel
  e immagine); immagini firmate con provenienza; una politica di aggiornamento delle dipendenze.
- **Criterio di accettazione**: (a) la release allega una SBOM (CycloneDX o SPDX) per le wheel e
  per l'immagine; (b) l'immagine è costruita dalle wheel rilasciate con requisiti con hash e
  firmata (per esempio con Sigstore), e la firma è verificata in un passo di CI; (c) una scansione
  delle vulnerabilità dell'immagine gira in CI e la sua politica (che cosa blocca una release) è
  scritta.
- **Distanza**: media. Pubblicazione, attestazioni, un'immagine di produzione, una SBOM e una
  scansione esistono; la firma deve girare una volta su un tag reale, e mancano ancora un lock
  file e una politica di scansione scritta.

## 12. Test di sicurezza

- **Beta oggi**: revisioni avversarie di un secondo modello con sonde che riproducono gli
  attacchi, ogni correzione coperta da un test di regressione (`tests/test_security.py`,
  `tests/server/`, `tests/live/test_review_fixes.py`, `packs/sdlc/tests/test_review_fixes.py`;
  [threat model](security/threat-model.md)). Ruff esegue le regole `S` (sicurezza). Nessuna
  scansione delle vulnerabilità delle dipendenze dei pacchetti, nessun fuzzing, nessun test
  esterno. `SECURITY.md` chiama il progetto una beta, non pronta per la produzione.
- **Requisito di produzione**: una scansione delle dipendenze e statica in CI; fuzzing dei parser
  che ricevono input non fidato (YAML delle linee, output dei modelli, API HTTP); un penetration
  test esterno della Control Room prima della prima release di produzione; un processo di
  segnalazione con tempi di risposta.
- **Criterio di accettazione**: (a) la scansione in CI gira a ogni pull request con una politica di
  fallimento scritta; (b) target di fuzzing per il caricamento delle linee, l'output strutturato
  dei modelli e l'API, eseguiti per un tempo dichiarato a ogni release senza crash aperti; (c) un
  rapporto di un tester esterno con ogni risultato grave corretto o accettato per iscritto
  dall'Architect.
- **Distanza**: media. La pratica interna di revisione è solida; test esterno e fuzzing richiedono
  persone e tempo fuori da questo repository.

## 13. Protezione dei dati e AI Act, per pack

- **Beta oggi**: [AI Act](ai-act.md) collega le funzioni del motore agli articoli, segnalato per
  revisione legale, e dice che Magister da solo non rende conforme un'installazione (garanzie 7).
  Una mappatura per pack è nella ROADMAP (Fase 2, "`docs/ai-act/` mapping per pack"). La PR #25
  (pack HR, ADR 0017 Proposed) aggiunge una mappatura per il recruiting, che il pack stesso tratta
  come ad alto rischio (Allegato III punto 4(a), come citato lì), segnalata per revisione legale.
  Conservazione e cancellazione dei payload non sono implementate (area 6). I pack girano su dati
  sintetici.
- **Requisito di produzione**: per ogni pack usato in produzione, una mappatura rivista da un
  legale qualificato; una valutazione d'impatto sulla protezione dei dati dove si trattano dati
  personali; conservazione e cancellazione funzionanti (area 6); istruzioni per l'uso per pack.
- **Criterio di accettazione**: (a) la mappatura di ogni pack cita i suoi articoli e riporta nome
  e data della revisione legale; (b) una richiesta di cancellazione dei dati di una persona è
  eseguita in un test e lascia verificabile ogni catena; (c) le istruzioni per l'uso di ogni pack
  elencano che cosa resta da fare a chi lo installa.
- **Distanza**: grande. La revisione legale è fuori dall'ingegneria, e la cancellazione dipende
  dall'area 6.

Questa pagina non fa affermazioni legali proprie; riporta dove altri documenti citano articoli.
Tutte queste affermazioni richiedono una revisione legale umana.

## 14. Aggiornamento e migrazione

- **Beta oggi**: `main` è a 0.1.0b1, con una sola fonte di versione per pacchetto e i pack
  vincolati a `magister>=0.1.0b1,<0.2`. FinOps, il pack spec e il pack PM scrivono JSON con un
  identificativo `format`; la catena di audit e gli archivi no. Le linee hanno una `version` e
  un'impronta controllata mentre una run è attiva (`src/magister/line.py`,
  `src/magister/engine.py`). Le catene vecchie devono continuare a verificarsi (l'ADR 0008 fissa le
  teste delle demo). Non ci sono uno strumento di migrazione, una politica di deprecazione né una
  compatibilità dichiarata per API, CLI o formati archiviati.
- **Requisito di produzione**: le regole di compatibilità dell'ADR 0019: formati archiviati
  versionati con migrazioni, contratti di pack e linee versionati, API pubblica e CLI con una
  politica di deprecazione, e un percorso di aggiornamento testato da ogni minor release
  precedente.
- **Criterio di accettazione**: (a) un test di aggiornamento in CI installa la release precedente,
  scrive run (finite, in attesa a un gate, fermate dall'Andon), aggiorna, e controlla che le catene
  si verifichino e che le run ripristinate proseguano o finiscano come fallite con un record; (b) il
  changelog elenca ogni deprecazione con la release che la rimuove; (c) l'API pubblica documentata
  è controllata in CI rispetto alla release precedente (per esempio confrontando `__all__` e il
  documento OpenAPI).
- **Distanza**: media. Le regole costano poco se adottate ora (ADR 0019); costano molto se ogni
  funzionalità viene unita senza.

## 15. Politica di supporto

- **Beta oggi**: `SECURITY.md` chiede segnalazioni private e punta a una presa in carico entro 5
  giorni lavorativi, e chiama il progetto una beta (0.1.0b1), non pronta per la produzione. Non c'è una dichiarazione delle versioni
  supportate, delle versioni di Python per release, o di per quanto tempo una release riceve
  correzioni. La CI prova Python da 3.10 a 3.13 su Ubuntu (più Windows per alcuni pack);
  [getting started](getting-started.md) documenta i limiti di piattaforma (per esempio le parti
  solo POSIX).
- **Requisito di produzione**: una politica di supporto scritta: quali release ricevono correzioni
  di sicurezza e per quanto tempo, versioni di Python e sistemi operativi supportati, e i tempi di
  risposta che i maintainer possono garantire.
- **Criterio di accettazione**: un `SUPPORT.md` (o una sezione di `SECURITY.md`) approvato dal
  proprietario, coerente con la matrice di CI e con le note di piattaforma, e citato dal README.
- **Distanza**: piccola. Un documento; la parte difficile è l'impegno del proprietario, non
  l'ingegneria.

## Tenere vera questa pagina

- Ogni pull request di funzionalità dichiara la sua distanza dalla produzione (ADR 0019, regola 6)
  e, quando ne chiude una parte, aggiorna qui l'area con le evidenze.
- Quando il criterio di un'area è verificato, registrare chi l'ha verificato e quando, e mantenere
  la verifica eseguibile.
- Non cambiare la dimensione di una distanza senza una ragione nella stessa riga.
