# Magister e Orca: un confronto basato sulle prove

*[English](orca.md)*

Stato: analisi, non decisione. Questo documento non cambia Magister; le idee in fondo richiedono
l'approvazione dell'Architect, e alcune un ADR.

## Che cosa è stato letto, e come

| | Orca | Magister |
|---|---|---|
| Repository | [stablyai/orca](https://github.com/stablyai/orca), MIT, TypeScript (app desktop Electron, CLI, app mobile, relay cloud) | questo repository, Apache-2.0, Python |
| Commit letto | [`3ef7eebe10423b5a7e1d6c41476dbe1c1c35a3ae`](https://github.com/stablyai/orca/tree/3ef7eebe10423b5a7e1d6c41476dbe1c1c35a3ae) (2026-12-17T14:58:19Z, versione 1.4.214 in `package.json`) | `afbeb7f` (`main`, 2026-12-17) |
| Data della lettura | 2026-12-17 | 2026-12-17 |
| Metodo | clone superficiale in una cartella di lavoro fuori da questo repository, solo lettura; nessuno script di installazione, binario o test è stato eseguito | codice e documentazione di questo repository |

Il sito di documentazione di Orca è generato dallo stesso repository (`docs/site/content/docs/`,
pubblicato su orca.dev/docs), quindi documentazione e codice sono stati letti allo stesso commit.
Ogni percorso di Orca qui sotto è relativo a quel commit. Orca è grande (circa 48.000 file): sono
stati letti solo i percorsi citati. "Non trovato nel codice" vuol dire che una ricerca mirata a
quel commit non ha trovato nulla, non che non possa esistere altrove; "non presente" vuol dire
che è la documentazione del progetto stesso a dirlo assente o rimandato.

I repository della comunità sono stati letti allo stesso modo (commit e data in
[Plugin della comunità](#plugin-della-comunità)).

L'ipotesi di partenza, dalla sessione che coordina: *Orca è uno strumento per sviluppatori che
fa girare flotte di agenti di codifica; Magister è uno strato di governo; potrebbero essere
complementari.* Le verifiche qui sotto non l'hanno smentita. Hanno però trovato una
sovrapposizione reale (entrambi hanno "gate", approvazioni, viste dei costi e isolamento degli
spazi di lavoro) dove i due progetti intendono cose diverse con la stessa parola.

## Che cos'è Orca

Un IDE desktop (Electron) per far lavorare in parallelo molti agenti di codifica (Claude Code,
Codex e una quarantina di altre CLI, 42 righe in
`docs/site/content/docs/agents/supported.mdx`) in worktree git separati, sulla macchina locale,
su un host SSH, su un "Remote Orca Server" associato o su una VM cloud per workspace
(`docs/site/content/docs/ways-to-run.mdx`). Sopra a questo:

- **Orchestrazione**: un agente coordinatore crea una Run e dei Task con dipendenze, e avvia
  worker supervisionati nei loro worktree; i worker riferiscono per posta (`worker_done`), fanno
  domande e possono essere bloccati da "decision gate"
  (`docs/site/content/docs/cli/orchestration.mdx`, `src/main/runtime/orchestration/`). La stessa
  pagina segna la funzione come sperimentale.
- **Bot**: agenti di lunga durata con una cartella di memoria che ricevono lavori da chat, Slack,
  Linear, GitHub, webhook o pianificazioni, passano il lavoro sul codice ai worker e tornano con
  una pull request (`docs/site/content/docs/bots/index.mdx`, `src/main/bots/`).
- **Strumenti di revisione**: un visualizzatore di diff con note su righe precise inviate
  all'agente in un unico blocco (`docs/site/content/docs/review/annotate-ai-diff.mdx`),
  commit/push/PR dall'app (`review/commit-push.mdx`) e un'attribuzione locale delle righe tra AI
  e umano (`review/attribution.mdx`).
- **App mobile e controllo remoto**: un telefono associato a un desktop o a un server può
  seguire e guidare gli agenti, inviare input al terminale e leggere file
  (`docs/site/content/docs/mobile.mdx`).
- **Monitoraggio dei consumi**: uso del piano e limiti di frequenza per fornitore, costo stimato
  da una tabella prezzi locale (`docs/site/content/docs/agents/usage-tracking.mdx`,
  `src/main/rate-limits/`).

Si presenta come strumento di produttività personale dello sviluppatore: un bot lavora "con il
tuo accesso" (`bots/security.mdx`, primo paragrafo).

## Che cos'è Magister

Un motore indipendente dal dominio per linee di agenti AI sotto controllo umano (`AGENTS.md`):
una linea è un dato (stazioni e gate, `src/magister/line.py`), il motore impone che nessun passo
di scrittura o esterno consumi output AI che nessun gate ha revisionato, decidono solo gli esseri
umani con separazione dei compiti, ogni run ha una traccia di audit concatenata con hash, la
spesa è limitata prima di ogni chiamata e chi ne ha titolo può tirare l'Andon
([Garanzie](../guarantees.md)). La logica di dominio sta nei pack; il pack SDLC porta un ticket
fino a una pull request attraverso tre gate umani
([ADR 0011](../adr/0011-sdlc-pack-change-request-to-pr.md), Proposed).

## Tabella delle funzioni

Ogni cella cita un file, una pagina di documentazione o un ADR. I percorsi di Orca sono relativi
al commit indicato sopra; `docs/…` dal lato Orca significa `docs/site/content/docs/…`.

| Tema | Orca | Magister |
|---|---|---|
| Unità di lavoro | Worktree + sessione d'agente; Run di orchestrazione → Task → Dispatch (`cli/orchestration.mdx`, "Core model") | Run di una linea congelata di stazioni e gate (`src/magister/line.py`, `src/magister/engine.py`) |
| Chi pianifica il lavoro | Un **agente** coordinatore divide il lavoro in task durante la run (`cli/orchestration.mdx`) | Un **architect** umano definisce la linea prima; gli agenti non possono cambiarla durante una run ([Garanzie](../guarantees.md)) |
| Isolamento degli agenti in parallelo | Un worktree git per worker; facoltativi host SSH, server remoto o VM cloud per workspace (`model/worktrees.mdx`, `ways-to-run.mdx`) | Non presente come spazi di lavoro degli agenti: le stazioni agente e ispettore sono in sola lettura e non agiscono sul mondo ([Garanzie](../guarantees.md)); il pack SDLC copia il repository in una cartella temporanea per il controllo, che **non** è una sandbox (`packs/sdlc/README.md`, "The check is not a sandbox") |
| Che cos'è un "gate" | Una domanda posseduta dal coordinatore che blocca un task; la risolve qualunque chiamante legato alla run, coordinatore compreso; vale la prima risoluzione (`cli/orchestration.mdx` "Decision gates", `src/main/runtime/rpc/methods/orchestration/access/run-access-rules.ts` `gateResolveAccess`) | Una posizione della linea che solo un umano con ruolo di validator può decidere; agenti e principal di sistema sono rifiutati, chi ha avviato non può approvare, chi ha modificato non approva la propria modifica (`src/magister/engine.py` `decide`, intorno alla riga 944) |
| Si registra chi ha risolto un gate | Non trovato nel codice: l'aggiornamento di `decision_gates` salva stato, risoluzione e ora, non chi risolve (`src/main/runtime/orchestration/db/decision-gates/decision-gate-store.ts:129`) | Sì, attore e ruolo nella catena di audit, legati al contenuto visto (`seen_sha256`, `src/magister/engine.py:919`; [ADR 0009](../adr/0009-gates-bind-what-side-effects-act-on.md)) |
| Permesso predefinito dell'agente | Per chat (e quindi bot) il predefinito è Full access (`src/shared/settings/default-native-chat-settings.ts:23`, `nativeChatPermissionMode: 'full-access'`; `bots/security.mdx` "Permissions") | Gli agenti non hanno strumenti di scrittura; gli strumenti dichiarano il loro effetto, e una stazione di scrittura/esterna a valle di output AI non revisionato è rifiutata al caricamento ([Garanzie](../guarantees.md)) |
| Approvare una richiesta di permesso dell'agente | Una persona nell'interfaccia; facoltativamente il coordinatore può approvare quelle dei worker, disattivato per default (`src/shared/settings/default-global-settings.ts:174`, `orchestrationCoordinatorApprovalsEnabled: false`; `cli/orchestration.mdx`); per un bot, "chi l'ha chiesto può approvare" (`bots/security.mdx`, "Permissions") | Non applicabile: le stazioni non chiedono permessi durante la run; la linea li dichiara |
| Decisione umana prima di push o merge | Push e PR sono azioni dell'utente nell'app; il force-push solo come azione esplicita separata (`review/commit-push.mdx`, "Push"). Per i bot, "fai merge solo quando il proprietario lo chiede" è una regola nel prompt (`src/main/bots/bot-preamble.ts:96`), che la documentazione elenca tra le "regole date al bot", non tra quelle "imposte da Orca" (`bots/security.mdx`). Un'imposizione del motore prima del push: non trovata nel codice | `open_pr` è una stazione `external` dopo `gate_release`; il motore rifiuta la linea se una stazione di scrittura/esterna consuma output AI non revisionato ([ADR 0011](../adr/0011-sdlc-pack-change-request-to-pr.md), [Garanzie](../guarantees.md)) |
| Feedback all'agente per la rilavorazione | Note ancorate alle righe di un diff, inviate a un agente scelto in un unico blocco; le note non risolte si reinviano (`review/annotate-ai-diff.mdx`) | Un rifiuto richiede una nota; la nota arriva alla stazione indicata da `on_reject` del gate come `feedback` (`src/magister/engine.py:1049`, `StationContext.feedback`); testo libero, non ancorato alle righe ([Control Room](../control-room.md), "Approvals") |
| Run avviate da eventi | Slack, Linear, GitHub, webhook, pianificazioni (cron, RRULE) (`bots/index.mdx`, `cli/automations.mdx`); un webhook parte per chiunque abbia l'URL, a meno di impostare un segreto di firma (`bots/security.mdx:80`) | Non presente: webhook rimandati ([ADR 0006](../adr/0006-control-room.md), elenco fuori ambito); uno scheduler avrebbe bisogno dell'identità di un manager per i modelli reali ([ADR 0010](../adr/0010-control-room-live-lines.md), decisione aperta 2) |
| Chi può avviare | Lista "Who can ask" per bot, controllata da Orca Cloud; le richieste girano con l'accesso del proprietario del bot (`bots/security.mdx`, "Who can ask") | Per ruolo: `start_live_run` per manager e architect; i rifiuti sono registrati (`run.start_denied`) ([Garanzie](../guarantees.md), [ADR 0010](../adr/0010-control-room-live-lines.md)) |
| Traccia di audit | Cronologia delle chat, delle esecuzioni delle automazioni, delle chiamate webhook, un registro eventi degli item in SQLite (`bots/security.mdx` "What you can review"; `src/main/bots/bot-items-schema.ts:63`, tabella `item_events`). Catena di hash o firma: non trovate nel codice | Catena SHA-256 per run, sigillata alla chiusura, trigger SQLite append-only, HMAC facoltativo (`src/magister/audit.py`, [Audit trail](../audit.md)) |
| Chi ha chiesto | Aggiunge "asked by … via …" ad alcuni testi che il bot scrive per conto d'altri (`bots/security.mdx`, "Enforced by Orca") | Ogni record riporta attore e ruolo ([Audit trail](../audit.md)) |
| Costi e quote | Mostra uso del piano, limiti di frequenza, un avviso all'80%, spesa stimata da una tabella prezzi locale (`agents/usage-tracking.mdx`); può passare Codex a un altro account salvato quando si raggiunge un limite (stessa pagina). Un tetto di spesa che ferma l'agente: non trovato nel codice (`spendLimit` in `src/main/rate-limits/providers/claude/claude-usage-credits.ts` è letto dal fornitore e mostrato) | Budget controllato prima di ogni chiamata contro spesa più caso peggiore del tentativo successivo; tetti per fornitore con prenotazioni atomiche; Andon di budget ([Garanzie](../guarantees.md), `src/magister/engine.py` intorno alla riga 299) |
| Fermare il lavoro | Fermare un worker o un dispatch; spegnere i bot; mettere in pausa le automazioni (`cli/orchestration.mdx`, `bots/security.mdx` "Take access back") | Andon per una run o per tutte, da manager/architect, registrato ([Control Room](../control-room.md)) |
| Telemetria | Tracer di span proprio che scrive record anonimizzati su file locali (`src/main/observability/tracer.ts`); telemetria di prodotto verso PostHog, disattivabile (`telemetry.mdx`). OpenTelemetry: non trovato nel codice | Trace e metriche OpenTelemetry (`src/magister/telemetry.py`, [Osservabilità](../observability.md)) |
| Mobile | App nativa associata con un codice; token di dispositivo persistente; il telefono legge file, invia input al terminale, controlla gli agenti; "non è una sandbox aziendale in sola lettura o per repository" (`mobile.mdx`, "Pairing"); cifratura end-to-end con scambio di chiavi `tweetnacl` (`src/main/runtime/rpc/server/pairing/e2ee-keypair.ts`) | Control Room web dietro un reverse proxy TLS; stessi ruoli e gate del desktop ([Control Room](../control-room.md), "On a phone") |
| Esecuzione remota | Host SSH, Remote Orca Server (`orca serve`), VM cloud per workspace nell'account cloud dell'utente (`ways-to-run.mdx`, `remote-servers.mdx`) | Non presente: gli handler girano nel processo del motore; handler fuori processo pianificati ([Garanzie](../guarantees.md), "Not enforced today" 1); un confine di controllo con utente separato è proposto nella PR #19 (ADR 0014, Proposed, non su `main`) |
| Segreti | Portachiavi del sistema operativo dove disponibile, altrimenti file `0600`; l'ambiente dei server MCP a comando è salvato in chiaro (`bots/security.mdx`, "Secrets") | Nessun segreto nel repository; chiavi dei fornitori dall'ambiente, mai in risposte, log o database ([ADR 0010](../adr/0010-control-room-live-lines.md), elenco dei test) |
| Protocollo di integrazione per agenti | CLI `orca` per gli agenti (`cli/overview.mdx`), client ACP (`src/main/acp/`), server MCP configurati per gli agenti (`agents/mcp-servers.mdx`). Orca stesso come server MCP: non trovato nel codice (vedi `orca-mcp` della comunità) | API HTTP con OpenAPI (`src/magister/server/app.py`, `/api/v1`). MCP: citato come principio (`AGENTS.md`, principio 6), non trovato nel codice |
| Mappatura normativa | Non trovata nella documentazione (cercati "AI Act", "EU AI", "Article 14" in `docs/` di Orca) | Mappatura EU AI Act, segnalata per revisione legale ([AI Act](../ai-act.md)) |
| Ambito di dominio | Sviluppo software | Qualunque dominio tramite pack (data, SDLC su `main`; spec, SDD, HR, PM, FinOps in PR bozza aperte) |

## Dove si sovrappongono

- **Entrambi separano il lavoro dell'agente dalla copia dell'umano.** Orca con un worktree git
  per worker (e volendo una VM); Magister rendendo gli agenti di sola lettura e facendo agire gli
  strumenti su una cartella di lavoro. Nessuno dei due, oggi, esegue per default il codice
  scritto dal modello in una vera sandbox: il worktree locale di Orca gira come l'utente; il
  controllo del pack SDLC di Magister lo dichiara nel suo README.
- **Entrambi hanno "gate" e approvazioni**, con significati diversi (tabella sopra). Il gate di
  Orca serializza una decisione in un grafo di task; quello di Magister è un punto di controllo
  solo umano che il motore impone per posizione.
- **Entrambi rimandano all'agente il feedback di revisione.** Quello di Orca è più ricco
  (ancore alle righe, invio in blocco, risolvi/reinvia); quello di Magister è legato al contenuto
  visto e registrato nella catena.
- **Entrambi mostrano i costi.** Orca mostra uso del piano e limiti delle CLI in abbonamento;
  Magister impone la spesa per i modelli via API. Nessuno dei due copre il caso dell'altro.
- **Entrambi chiedono una prova prima di dichiarare finito un processo.** Orca: un worker è
  distrutto solo con la prova che il processo non c'è più (`cli/orchestration.mdx`, "When a
  worker ends"); Magister: il recupero del registro solo per proprietari di cui è provata la fine
  ([ADR 0010](../adr/0010-control-room-live-lines.md), revisione R2).

## Dove differiscono

1. **Chi comanda.** In Orca un agente (coordinatore, bot) pianifica e può risolvere i gate; gli
   umani intervengono quando richiesto o quando lo scelgono. In Magister la linea è fissata da un
   umano prima della run, e decidono i gate solo gli umani.
2. **Imposto o raccomandato.** La pagina di sicurezza dei bot di Orca separa ciò che è "imposto
   da Orca" dalle "regole date al bot" e dice chiaramente che la seconda lista non è una
   garanzia. Le regole che più contano per il governo (niente merge non richiesti, bozza invece
   di invio, contenuto esterno trattato come dato) sono nella seconda lista. In Magister le regole
   equivalenti sono controlli del motore con test di regressione. È la differenza più netta, e
   Orca la documenta onestamente.
3. **Postura predefinita.** Orca imposta chat e bot su Full access e consiglia "Ask for
   approval" per i bot condivisi; Magister parte da "con gate" (`AGENTS.md`, principio 1).
4. **Registro.** Orca conserva cronologie utili; nessuna di quelle trovate è a prova di
   manomissione. La catena di Magister è fatta per essere verificata da terzi.
5. **Identità.** I bot di Orca agiscono come il loro proprietario su GitHub, Linear e Google; le
   richieste dei colleghi girano con l'accesso del proprietario. Magister registra il ruolo di
   ciascun umano e rifiuta per ruolo.
6. **Ampiezza.** Orca elenca 42 agenti, molti tipi di host, un'app mobile e un catalogo di
   plugin. Magister è stretto e profondo: un motore, pochi pack, una Control Room.

## Dove potrebbero essere complementari

Lo schema che si adatta a entrambi senza forzarne nessuno: **Orca produce, Magister governa ciò
che viene unito o rilasciato.**

```
Bot / worker Orca ── apre PR ──▶ linea Magister (pack) ──────────────────────────────▶ merge o rilascio
 (worktree, qualunque agente)     acquisisce la PR (tool, sola lettura, marca l'output come prodotto da AI)
                                  → verifica rispetto alla spec approvata → [gate_code: umano]
                                  → controlli → revisione AI (consultiva) → [gate_release: umano] → merge (external)
```

- Il lato Orca resta com'è: worker in parallelo, note sulle righe durante lo sviluppo, la sua PR.
- La linea Magister parte dove la modifica vuole uscire dalle mani dello sviluppatore: legge la
  pull request in sola lettura, registra lo SHA della testa e **deve marcare il diff come
  prodotto da AI**, così il motore richiede un gate umano prima di qualunque stazione che scriva
  o faccia merge. Senza quel marchio il diff entrerebbe come output di uno strumento e la
  garanzia principale del motore non si applicherebbe: è l'unico punto di progetto delicato, e
  richiede un ADR.
- Spesa: gli agenti di Orca girano su piani in abbonamento che il registro di Magister non vede.
  La linea può limitare solo le proprie chiamate (ispettori, riassunti); il confronto non deve
  promettere di più.
- Audit: la catena registrerebbe chi ha approvato quale SHA di testa e con quali controlli; le
  cronologie di Orca restano contesto per lo sviluppatore, non il registro.

## Idee da prendere

Per ogni idea: le prove in Orca, perché si adatta ai principi di Magister, la versione minima e
se serve un ADR. Nessuna è implementata qui.

### 1. Note di revisione ancorate alle righe, a un gate

- **Prove**: `review/annotate-ai-diff.mdx`: note fissate a righe o intervalli di un hunk,
  mantenute attraverso le modifiche, inviate in blocco, le non risolte reinviate col blocco
  successivo.
- **Adattamento**: principio 3 (verificabile: una nota che dice *dove* è una prova migliore del
  testo libero), principio 1 (rende più utile il rifiuto dell'umano senza indebolire il gate).
  Magister già rimanda le note di rifiuto (`src/magister/engine.py:1049`).
- **Versione minima**: una lista facoltativa di ancore su una decisione di rifiuto, ciascuna
  `{artifact_id, path, start_line, end_line, note}`, validata rispetto all'artefatto che il
  validator ha visto (stesso `seen_sha256`), salvata nel record di audit della decisione e passata
  alla stazione `on_reject` dentro `feedback`. La Control Room le mostra prima sugli artefatti
  diff del pack SDLC. Le ancore sono dati che l'agente legge, mai istruzioni che il motore esegue.
- **ADR**: sì. Cambia il record della decisione e lo schema di audit (CLAUDE.md chiede il plan
  mode per le modifiche ai record di audit).

### 2. Run avviate da eventi (Slack, Linear, GitHub)

- **Prove**: `bots/index.mdx`, `cli/automations.mdx`, `bots/security.mdx` ("Who can ask",
  webhook, segreto di firma); comandi di precheck che saltano una run pianificata
  (`cli/automations.mdx`).
- **Adattamento**: parziale. Gli inneschi sono utili (un ticket etichettato nel tracker avvia la
  linea SDLC), ma il modello di Orca, in cui le richieste girano con l'accesso del proprietario e
  basta l'URL di un webhook per partire, è in conflitto con i principi 1 e 8 e con la separazione
  dei compiti.
- **Versione minima**: un webhook firmato (HMAC, obbligatorio, non facoltativo) che avvia run
  **simulate** di una linea in lista consentita sotto un principal `system` registrato, con il
  contenuto dell'evento come dati iniziali della run, trattato come input non fidato. I modelli
  reali restano come oggi: un principal di sistema è rifiutato, quindi un innesco può solo
  *proporre* una run che un manager avvia, finché l'Architect non decide la
  [decisione aperta 2 dell'ADR 0010](../adr/0010-control-room-live-lines.md).
- **ADR**: sì (nuovo flusso di principal e una superficie in ingresso; risponde o estende la
  decisione aperta 2 dell'ADR 0010).

### 3. Viste di flotta e "serve te"

- **Prove**: `activity.mdx` (un flusso di eventi degli agenti su tutti i worktree; gli elementi
  che richiedono input non si possono archiviare), "Needs you" e "Waiting" con il motivo
  (`bots/index.mdx`); l'esterno `orca-viz` mostra in sola lettura il grafo dei task e i gate
  bloccanti.
- **Adattamento**: principio 4 (osservabile) e ruolo del manager. Magister ne ha già la maggior
  parte: le schermate Runs e Approvals coprono costi, Andon, gate in attesa su tutte le run
  ([Control Room](../control-room.md), "Screens").
- **Versione minima**: nella schermata Runs, il motivo per cui una run aspetta (quale gate, da
  quando, chi può decidere), e una vista della linea che evidenzia dove si trova ogni run attiva.
  Sola lettura, sugli endpoint esistenti.
- **ADR**: no, se legge solo ciò che l'API già restituisce; un emendamento all'ADR 0006 se serve
  un nuovo endpoint o permesso.

### 4. Esecutori remoti

- **Prove**: `ways-to-run.mdx` (host SSH, Remote Orca Server, VM cloud per workspace nell'account
  dell'utente), `remote-servers.mdx`, `src/main/ephemeral-vm/`.
- **Adattamento**: la parte utile per Magister è l'**isolamento**, non la comodità remota. "Gli
  handler sono codice fidato" e "i controlli sul codice scritto dal modello non sono in sandbox"
  sono lacune dichiarate ([Garanzie](../guarantees.md)). Un esecutore usa e getta per run è un
  modo per chiuderle.
- **Versione minima**: un'interfaccia di esecutore per un tipo di stazione (il controllo SDLC)
  con due implementazioni, locale (come oggi) e un container o VM usa e getta, con identità
  dell'esecutore e digest dell'immagine registrati nella catena di audit. Da coordinare con la PR
  #19 (ADR 0014, confine con utente separato) invece di duplicarla.
- **ADR**: sì (confine di sicurezza, presupposto di codice fidato).

### 5. Una via di integrazione tra Orca e Magister

- **Prove**: il ponte `orca-mcp` della comunità guida Orca da qualunque client MCP con gruppi di
  strumenti (`status`, `dispatch`, `admin`; tutti attivi per default, `lib/toolsets.mjs`), un log
  di audit NDJSON con oscuramento (`lib/audit.mjs`) e uno stato firmato HMAC da un firmatario con
  un utente diverso (`lib/store-signer.mjs`). La CLI di Orca è l'interfaccia che usano gli agenti
  (`cli/overview.mdx`).
- **Adattamento**: principio 6 (standard aperti, MCP). Conta la direzione:
  - **Orca → Magister (consigliata)**: un pack la cui prima stazione acquisisce una pull request
    in sola lettura, come in [Dove potrebbero essere complementari](#dove-potrebbero-essere-complementari).
    Nessuna dipendenza da Orca: legge la forge, non Orca.
  - **Magister come server MCP per agenti (possibile, stretto)**: strumenti di lettura
    (definizioni delle linee, stato delle run, artefatti approvati) e "proponi una run" per linee
    simulate. **Mai** uno strumento che decide un gate, rilascia l'Andon o avvia una run reale:
    gli agenti non possono avere quei permessi (separazione dei compiti).
  - **Un worker Orca come stazione Magister (non ora)**: un worker Orca scrive file ed esegue
    comandi, spesso in Full access; le stazioni agente di Magister sono di sola lettura per
    progetto. Dovrebbe essere una stazione `external` dietro un gate e dentro un esecutore
    isolato (idea 4).
- **Versione minima**: la stazione di acquisizione, in un pack, con il marchio "prodotto da AI".
- **ADR**: sì, per come l'output AI prodotto all'esterno entra in una linea (provenienza e regola
  sull'output AI non revisionato). Un server MCP sarebbe un secondo ADR.

### Scartate, e perché

| Funzione di Orca | Perché non per Magister |
|---|---|
| Gate che un agente può risolvere; il coordinatore che approva i permessi dei worker | Principio 1 e separazione dei compiti: agenti e principal di sistema non decidono |
| Full access come permesso predefinito | Principio 1 ("un'opzione di configurazione parte da con gate") e principio 8 (minimo privilegio) |
| Regole di governo come testo nel prompt ("merge solo se richiesto") | Principio 1: un gate non può essere qualcosa che si chiede a un modello di rispettare; Magister lo impone per posizione. I prompt possono aggiungersi a un gate, mai sostituirlo |
| "Chi ha chiesto può approvare"; richieste dei colleghi con l'accesso del proprietario | Separazione dei compiti e principio 3: il registro deve dire chi ha deciso, con il suo ruolo |
| Webhook che avviano lavoro per chiunque abbia l'URL, salvo aggiungere un segreto | Principio 8: un innesco in ingresso deve essere autenticato per default |
| Passare a un altro account salvato quando si raggiunge un limite | Aggirerebbe i tetti per fornitore e il registro di spesa (principio 3, garanzia di budget) |
| Associazione del telefono con input al terminale e accesso completo ai file | Principio 8; l'accesso da telefono alla Control Room passa già per gli stessi ruoli e gate. Una vista mobile in sola lettura o di sola approvazione si può riconsiderare più avanti, con il vincolo al contenuto visto |
| Memoria del bot che si modifica da sola e suggerimenti "look around" | Fuori dall'ambito di Magister (gli agenti non conservano stato tra run); non un conflitto, solo non una funzione di governo |

## Plugin della comunità

Letti ai commit qui sotto il 2026-12-17, in sola lettura. Il numero di stelle non è una prova e
qui non è usato.

| Repository | Commit | Che cosa aggiunge | Imposto o raccomandato |
|---|---|---|---|
| [i3ustudio37/orca-role-router](https://github.com/i3ustudio37/orca-role-router) (MIT) | `15385c1` | 11 ruoli (ricercatore, esecutore, revisori indipendenti…), gate di revisione prima dell'implementazione, regole di ripiego sulle quote, "consenso solo dalle parole del proprietario" (README) | Raccomandato: una skill e un hook `SessionStart` che inserisce un avviso nel contesto dell'agente (`hooks/session-start.sh`); uno script di anteprima offline che non guida Orca (README) |
| [nvergez/orca-viz](https://github.com/nvergez/orca-viz) (MIT) | `10e1560` | Una vista web locale del database di orchestrazione di Orca: grafo dei task, dispatch, gate, messaggi | Sola lettura imposta nel codice: `DatabaseSync(path, { readOnly: true })` (`src/server/sqlite.ts:26`); legge uno schema non documentato che può cambiare tra versioni di Orca (README) |
| [BuildContext/orca-mcp](https://github.com/BuildContext/orca-mcp) (MIT) | `0af74ab` | Un server MCP che permette a qualunque client MCP di avviare worker Orca nei worktree | I gruppi di strumenti limitano cosa può chiamare un client, tutti attivi per default (`lib/toolsets.mjs`); log di audit NDJSON con oscuramento, nessuna catena di hash trovata (`lib/audit.mjs`); stato firmato HMAC con la chiave tenuta da un firmatario con utente separato (`lib/store-signer.mjs`) |
| [bestagentkits/orca-mcp](https://github.com/bestagentkits/orca-mcp) (MIT) | `96abde0` | Una scheda di progetto per un server MCP sopra Orca | Nessun codice a quel commit (solo `README.md` e `LICENSE`) |
| "Conflux" | — | Non trovato: una ricerca su GitHub di Conflux con Orca, agenti o billing ha trovato solo progetti non collegati. L'affermazione che aggiunga limiti di spesa non è verificata | — |

Che cosa dicono le lacune che colmano: la comunità aggiunge separazione dei ruoli, gate di
revisione, ripieghi sulle quote, una superficie MCP e una vista delle run, cioè le lacune di
governo e di visibilità che mostra la tabella sopra. Quasi tutto è raccomandato, non imposto; la
sola lettura di orca-viz e il firmatario con utente separato di orca-mcp sono le eccezioni.

## Limiti di questo confronto

- Orca cambia in fretta (il commit letto aveva pochi minuti); ricontrollare prima di basarsi su
  una cella.
- Sono stati letti solo i percorsi citati. Una funzione che Orca ha altrove può mancare dalla
  tabella; le celle "non trovato nel codice" sono le più esposte all'errore, e sono scritte così.
- Non è stato eseguito nulla. Le affermazioni di Orca su cifratura, controlli di "Who can ask"
  in Orca Cloud e "look around" in sola lettura sono state confrontate con il codice dove il
  codice è nel repository (`src/main/bots/bot-look-around-policy.ts` impone una lista di letture
  consentite al momento della chiamata degli strumenti); i controlli lato server di Orca Cloud
  sono in `cloud/` e non sono stati rivisti.
- Le funzioni di Magister in PR bozza aperte (#15–#25) sono citate come tali e non contate come
  presenti.
