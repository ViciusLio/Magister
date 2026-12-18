# Copione della demo

[English](demo.md)

Il copione di chi presenta, per una sessione dal vivo di 26 minuti, più le domande. Mostra:

1. **come funziona Magister**: gli agenti fanno girare una linea, le persone decidono ai gate,
   tutto viene registrato;
2. **quanto è facile configurarlo**: un file YAML per il modello, uno per il server;
3. **il suo potenziale**: budget e Andon, approvazioni legate agli hash, un registro di audit
   verificabile, OpenTelemetry;
4. **l'ampiezza dei casi d'uso**: vedi [Casi d'uso](use-cases.it.md);
5. **casi d'uso che girano davvero**: la linea dei dati e quella delle specifiche su un modello
   reale con la tua chiave, e la linea SDLC (simulata su `main`, con uno spazio pronto per un
   run reale).

I percorsi sono due e servono entrambi:

| Percorso | Cosa gira | Dove |
|---|---|---|
| **Windows (locale)** | Caso d'uso 1 (linea dei dati), simulato e con modello reale; la Control Room; il registro della spesa e la verifica dell'audit | il tuo portatile, ambiente virtuale Python, niente Docker |
| **Codespace** | Caso d'uso 2 (linea SDLC, richiede Linux); tracce in Jaeger | nel cloud di GitHub, da `.devcontainer/devcontainer.json` |

Ogni passo dice cosa **mostrare**, cosa **dire**, cosa **aspettarsi** e cosa fare **se non va**.
I comandi segnati *provato* sono stati eseguiti su Windows 11 con PowerShell 5.1 mentre questa
pagina veniva scritta. Quelli segnati *CI* girano a ogni pull request su GitHub Actions (Linux).
Quelli segnati *non eseguito* richiedono una chiave API reale, che non era disponibile: seguono
[Modelli reali](models.md), i cui adapter sono provati solo contro un server finto.

## Installazione in 5 minuti (Windows, PowerShell)

Python 3.10 o successivo e git. Da una cartella vuota:

```powershell
git clone https://github.com/ViciusLio/Magister
cd Magister
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[server,live]" -e packs/data -e packs/pm -e packs/sdlc -e packs/spec
magister demo
```

*Provato.* L'ultima riga stampa `installed demos: data, pm, sdlc, spec`. Se `Activate.ps1` è bloccato,
esegui prima `Set-ExecutionPolicy -Scope Process RemoteSigned` (vale solo per questa finestra).

Primo run, simulato (nessuna chiave; circa 10-20 secondi su un portatile, la prima volta di più):

```powershell
magister demo data --out demo\careful
```

*Provato.* Alla fine, aspettati:

```
  final status    completed (expected for 'careful': completed)
  published       yes
  model cost      $0.0110 over 5 calls
  audit chain     verified, head 6fb0873b9ac974f6 (42 records)
```

Un modello reale: copia la configurazione d'esempio, tieni un provider, metti la chiave
nell'ambiente.

```powershell
Copy-Item magister.models.example.yaml magister.models.yaml   # ignorato da git
notepad magister.models.yaml
```

Per questa demo, la sezione dei provider deve essere esattamente:

```yaml
version: 1
providers:
  groq:
    api_key_env: GROQ_API_KEY
    model: openai/gpt-oss-120b
    budget_usd: 1.00   # tetto per questo provider nel registro della spesa
    # Niente prezzi, di proposito: ogni chiamata è addebitata al suo tetto (0,05 USD ogni 1024
    # token iniziati del max_tokens della stazione: da 0,05 a 0,20 USD a chiamata sulla linea
    # data), un limite superiore e mai zero, così lo stop sul budget del segmento 3 può scattare.
    # Il "{input: 0, output: 0}" dell'esempio è giusto per un piano gratuito ma rende zero ogni
    # caso peggiore.
```

```powershell
$env:GROQ_API_KEY = "<la tua chiave>"   # solo questa finestra; mai in un file che committi
magister models list                    # chiave presente? la chiave non viene mai stampata
magister models check --provider groq
```

*`models list` provato* (senza chiave mostra `no` nella colonna della chiave). *`models check`
non eseguito con una chiave*: senza stampa `FAIL  groq ... environment variable GROQ_API_KEY is
not set`; con una chiave valida dovrebbe stampare `ok`, la latenza e il costo di una chiamata
minima.

Esistono piani gratuiti per Groq, Gemini, OpenRouter e altri (vedi
[Modelli reali](models.md#getting-a-free-key)); imposta anche un limite di spesa nella console
del provider.

## Prima che arrivi il pubblico (20 minuti)

**Windows, Control Room.** Uno script scrive la configurazione del server con quattro persone
demo e una chiave di audit, e stampa i loro token:

```powershell
$env:MAGISTER_DEMO_DATA = "$PWD\demo-data"
python deploy\magister_demo.py config
python deploy\magister_demo.py tokens
magister serve --demo --demo-tokens demo-data\identities\tokens.json --config demo-data\config\server.yaml --db demo-data\magister.db
```

*Provato.* `tokens` stampa una riga per persona (`anna` architect, `vera` e `hugo` validator,
`marco` manager). Token e chiave HMAC stanno in `demo-data\identities`; la configurazione
contiene solo i digest SHA-256. Tieni aperta questa finestra: il server gira lì. Stampa `DEMO
MODE, not for real use`.

- Apri <http://127.0.0.1:8000/visual#/guide> e incolla il token di anna. È la **demo
  guidata**: un banner rosso dice *DEMO, non per uso reale*, e il pannello **Persone della
  demo** elenca ogni persona, il suo ruolo, cosa può fare e il suo token, con un pulsante Copia.
- Copia il token di vera. Apri <http://localhost:8000> in una finestra privata e incollalo.
  (`127.0.0.1` e `localhost` sono origini diverse, quindi le due sessioni non condividono il
  cookie.)

**Cosa è la modalità demo, e cosa no.** `--demo` aggiunge il banner e il pannello delle persone;
non aggiunge alcun modo di agire come un altro: ogni azione richiede comunque il token di quella
persona. Il server rifiuta `--demo` se non è in ascolto su loopback senza `--allow-remote` né
un'origine pubblica, mostra i token solo a una persona autenticata il cui browser gira sullo
stesso computer, mostra solo i token il cui digest è nella configurazione e scrive
`demo.started` nel registro di audit ([ADR 0020](adr/0020-control-room-visual-views.md)). Mai
usarla con i token di persone reali. Senza `--demo-tokens` il pannello elenca persone e ruoli e
dice come stampare i token; senza `--demo` non ci sono né banner né pannello, e la guida
funziona lo stesso.

Per il segmento con modello reale nella Control Room, ferma il server (Ctrl+C), poi:

```powershell
$env:GROQ_API_KEY = "<la tua chiave>"
$env:MAGISTER_DEMO_LIVE_PROVIDER = "groq"
# budget del run: il caso peggiore della linea, qui 1,70 USD (MAGISTER_DEMO_LIVE_BUDGET_USD per
# fissarne un altro); tetto del provider 1.00 (MAGISTER_DEMO_PROVIDER_CAP_USD)
python deploy\magister_demo.py config      # ora dice: Live models: ON for retail_sales_live
magister serve --config demo-data\config\server.yaml --db demo-data\magister.db
```

Se la chiave manca, il server non parte. Senza `MAGISTER_DEMO_LIVE_PROVIDER` la configurazione
non ha `live_lines` e il server ospita solo linee simulate (ADR 0010). *Provato con un provider
locale irraggiungibile* (nessuna chiave disponibile): configurazione, avvio e stop sul budget si
comportano come descritto sotto; il rifiuto del validator è coperto dai test del server; *nulla
è stato eseguito contro un provider reale*.

**Codespace.** Su GitHub: **Code → Codespaces → Create codespace on main** (o sul branch che
presenti). Il container installa tutto (circa 3 minuti). Poi, nel suo terminale:

```bash
docker compose -f deploy/compose.yaml up -d otel-collector jaeger
export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf \
       OTEL_TRACES_EXPORTER=otlp OTEL_METRICS_EXPORTER=otlp OTEL_LOGS_EXPORTER=none \
       OTEL_SERVICE_NAME=magister-cli
opentelemetry-instrument magister demo sdlc --persona careful --workdir /tmp/rehearsal
```

La *CI* esegue gli stessi comandi su Linux. Apri la scheda **Ports**, apri nel browser la porta
16686 (Jaeger) e controlla che compaia il servizio `magister-cli`. Fai una prova di entrambi i
personaggi SDLC, poi sul palco usa cartelle `--workdir` nuove.

Il Codespace non ha chiavi di modelli a meno che tu ne aggiunga una come secret di Codespaces.
La demo SDLC non ne ha bisogno, e non deve vederne: i suoi check eseguono codice che può leggere
l'ambiente. Se hai aggiunto un secret, lanciala come sotto, con `env -i`.

## La modalità guidata in un minuto

La scheda **Guida** (`/visual#/guide`, anche *Demo guidata ↗* nella pagina della Control Room) è
fatta per chi non è sviluppatore:

- **Scegli cosa mostrare**: sei scenari, ognuno una garanzia. *Percorso felice*, *Rifiuto e
  rilavorazione*, *Separazione dei compiti*, *Il validatore mette il timbro: il controllo lo
  ferma lo stesso*, *Andon e stop di budget* spuntano la loro lista da
  soli dal registro di audit del run che segui; *Audit manomesso scoperto* è un esercizio da riga
  di comando su una copia di un database, da spuntare a mano.
- **I casi d'uso**: una scheda per ogni pacchetto installato, a parole semplici: il problema,
  cosa fanno gli agenti, dove decidono le persone, cosa è simulato e a cosa fare attenzione. I
  pacchetti forniscono il testo in `magister_usecase.yaml`
  ([Pacchetti](packs.md#use-case-card-for-the-guided-demo)).
- **Storia dal vivo → Guida**: accanto al disegno della linea, una guida dice cosa succede ora e
  cosa fare dopo, per la persona che guarda. Per esempio: *"Il gate `gate_profile` aspetta che
  una persona decida sul lavoro di `profile`. Hai avviato tu questa esecuzione, quindi deve
  decidere un'altra persona (separazione dei compiti)... entra come hugo (validatore) o vera
  (validatore)."*, oppure il suggerimento *"Rifiuta con una nota per vedere l'agente
  rifare il lavoro (2 tentativi su 2 rimasti)."*
- Ogni parola con un **?** (gate, Andon, budget, catena di audit, simulato o reale, ruoli...)
  apre una spiegazione di due righe con il link alla sua pagina. Premi **P** per la modalità
  presentazione.

La guida legge soltanto: dice cosa il motore accetterebbe o rifiuterebbe, e a decidere resta il
motore.

## Il copione (26 minuti)

| Ora | Segmento | Percorso |
|---|---|---|
| 0:00 | 1. Come funziona | Windows |
| 0:03 | 2. Caso d'uso 1, simulato: validator attento contro chi approva tutto, l'audit | Windows |
| 0:10 | 3. Caso d'uso 1 con un modello reale: budget, registro della spesa, audit | Windows |
| 0:15 | 4. FinOps: quanto è costato il lavoro, e cosa è stato buttato | Windows |
| 0:18 | 5. Caso d'uso 2: dal ticket alla PR, e una traccia | Codespace |
| 0:23 | 6. Una terza linea (specifiche), l'ampiezza dei casi d'uso, i limiti | Windows, [Casi d'uso](use-cases.it.md) |
| 0:26 | Domande | |

### 1. Come funziona (3 minuti)

**Mostra** la scheda Guida: la scheda *Consolidamento delle vendite giornaliere*. Leggi ad alta
voce il problema, poi apri la schermata Lines di anna: le stazioni di `retail_sales`, i tre gate
evidenziati.

**Di'**: "Magister fa girare linee di agenti AI come una fabbrica fa girare una linea di
produzione. Gli agenti producono; le persone tengono la corda. Tre ruoli umani: l'architect
definisce la linea, il validator decide ai gate, il manager guarda i costi e può fermare tutto
(l'Andon). Il motore rifiuta una linea in cui un output AI non revisionato potrebbe arrivare a
un passo che scrive o invia. Ogni passo finisce in un registro di audit concatenato con hash."

**Di'** (configurazione): "Tutto quello che vedrete è configurato da due piccoli file YAML: il
file dei modelli, un blocco per provider con la variabile della chiave, i prezzi e un tetto; e
il file del server, le persone con i digest dei token, una chiave di audit e quali linee possono
usare un modello reale." Mostra per qualche secondo `demo-data\config\server.yaml` e
`magister.models.yaml`.

### 2. Caso d'uso 1, simulato (7 minuti)

**La storia**: tre filiali mandano export giornalieri di vendite con i soliti difetti. I resi
sono importi negativi e sono legittimi. Le prime regole di pulizia dell'agente nascondono un
errore: la regola R5 scarta tutte le righe negative, e così il fatturato risulta gonfiato.

0. **Mostra** (anna, scheda Guida): scegli lo scenario **Rifiuto e rilavorazione**. Per ora
   la sua lista è vuota.
1. **Mostra** (anna): Runs → avvia `retail_sales`. Indica il chip "simulated model". Poi apri
   il run in **Storia dal vivo** e premi **P**: è lo schermo che segue il pubblico. La guida
   dice che il gate aspetta e che anna, che ha avviato il run, non può approvarlo
   (separazione dei compiti). *Facoltativo*: apri il gate come anna nella Control Room:
   Approva, Respingi e Modifica sono spenti e la pagina dice perché, prima di ogni clic. Il
   motore rifiuterebbe comunque un tentativo, e lo registrerebbe.
2. **Mostra** (vera): Approvals → `gate_profile`. Il report di qualità dei dati, chi l'ha
   prodotto e due SHA-256: registrato dal motore, calcolato dalla pagina. Approva.
   **Di'**: "l'approvazione è legata a questi byte esatti; se cambiano, il motore la rifiuta."
3. **Mostra** (vera): `gate_rules`. Trova R5. Rifiuta con una nota che dica che le righe
   negative **are refunds** (sono resi): *"R5 is wrong: the negative rows are refunds, keep them
   and flag them."* **Aspettati**: regole riviste (R5 diventa `flag_refunds`). Approva.
   *Se non va* (la stazione fallisce): l'agente simulato rivede le regole solo se la nota
   contiene "are refunds", in inglese; avvia un nuovo run.
4. **Mostra** (vera): `gate_publish`: il verdetto dell'ispettore etichettato **AI-generated,
   advisory** (consultivo) e "After approval, these steps act on the world". Approva.
   **Aspettati**: `completed`.
5. **Mostra** la storia di chi approva tutto, in un terminale:

   ```powershell
   magister demo data --persona rubberstamp --out demo\rubberstamp
   ```

   *Provato.* **Aspettati**: `final status    failed (expected for 'rubberstamp': failed)`,
   `published       no`. **Di'**: "ogni gate è stato approvato senza leggere. `reconcile`, un
   controllo deterministico contro gli schemi noti degli export, ha trovato i resi scartati e
   `catalogue` ha rifiutato di pubblicare. Difesa in profondità che non dipende dalle persone,
   nei limiti di ciò che quegli schemi possono controllare."
6. **Mostra** la verifica dell'audit:

   ```powershell
   magister audit verify --db demo\careful\audit.db --require-sealed
   magister audit verify --db demo-data\magister.db --key-file demo-data\identities\audit.key
   ```

   *Provato.* **Aspettati**: `OK    retail-careful-seed7  42 records ...` e una riga `OK` per
   ogni run della Control Room (`model simulated, people real`). **Di'**: "chiunque abbia la
   chiave può ricalcolare la catena; modificare o cancellare un record la rompe."
7. **Mostra** come si rompe (scenario *Audit manomesso scoperto*), su una **copia**: il database
   della Control Room non viene mai toccato.

   ```powershell
   python deploy\magister_tamper_demo.py demo\careful\audit.db demo\tampered.db
   magister audit verify --db demo\tampered.db
   ```

   *Provato.* **Aspettati**: `Tampered copy: run retail-careful-seed7, record 9: approval at
   gate_profile changed to a rejection`, poi `FAIL  retail-careful-seed7  record 9
   (gate.decided) was altered` e codice di uscita 2. **Di'**: "qualcuno ha riscritto la storia:
   un'approvazione è diventata un rifiuto. Le impronte non tornano più, e la verifica dice quale
   record."

### 3. Caso d'uso 1 con un modello reale (5 minuti)

Scegli **una** delle due varianti; la riga di comando è più veloce e non dipende dal server.

**Riga di comando** (*stop sul budget provato con un provider locale irraggiungibile; la
chiamata reale non eseguita*):

La variabile della chiave deve essere impostata anche per questo passo: il provider viene costruito,
e rifiuta una chiave mancante, prima del controllo sul budget. Non parte nessuna chiamata, quindi
basta un segnaposto (senza, il comando si ferma con `error: provider groq: environment variable
GROQ_API_KEY is not set`, exit 2).

```powershell
$env:GROQ_API_KEY = "segnaposto-non-una-chiave"   # solo per questo stop; per il run qui sotto usa la chiave vera
magister demo data --live --provider groq --budget-usd 0.01 --allow-low-budget --ledger demo\spend.db --out demo\live-stop
```

**Aspettati** (senza prezzi, il caso peggiore di ogni chiamata è il suo tetto, almeno 0,05 USD, più
dell'intero budget, e il motore si ferma prima della prima chiamata):

```
09:00:05  ANDON    pulled automatically: budget_exceeded (spent $0.0000 of $0.0100)
09:00:06  RUN      halted: budget_exceeded
          marco.manager: budget stop on a live run ... the simulated manager does not grant more.
  model cost      $0.0000 over 0 calls
```

**Di'**: "il motore controlla il caso peggiore della prossima chiamata prima di mandarla. Non è
partito nulla, non si è speso nulla, e lo stop è nel registro di audit." Poi il run reale:

```powershell
magister demo data --live --provider groq --budget-usd 1.75 --ledger demo\spend.db --out demo\live
magister models --ledger demo\spend.db list
magister audit verify --db demo\live\audit.db
```

**Aspettati** (*non eseguito*): una timeline in cui le righe delle chiamate al modello riportano
provider, modello e costo; uno stato finale che può differire dalla storia simulata ("Real
models do not follow the planted story, so the outcome is not compared"); `models list` con
`spent $...` per il provider; `OK ... model live, people simulated`. **Di'**: "il registro della
spesa del provider sopravvive tra run e processi; il suo tetto vale per ogni run che usa questo
provider con lo stesso file. Il limite di spesa nella console del provider è l'unico tetto che
vale ovunque."

**Control Room** (*non eseguito con un provider reale*): anna avvia `retail_sales_live`; la
pagina mostra provider, modello e budget e chiede un secondo clic. Con un budget di 0,25 USD e
le chiamate addebitate al loro tetto, l'Andon sul budget può fermare il run a metà: è il momento
del manager. La guida dice *"È scattato lo stop di budget"* e spunta il passo facoltativo dello
scenario *Andon e stop di budget*; con le linee simulate, mostra quello scenario con marco che
tira e rilascia l'Andon a mano. Entra come marco, apri Andon, rilascia il run con un motivo e un piccolo budget
extra. vera non può avviarlo (il motore rifiuta i validator: HTTP 403, registrato come
`run.start_denied`). Decidi ai gate come nel segmento 2. Spesa:
`magister models --ledger demo-data\magister.db list`.

**Se non va**: HTTP 401/403 vuol dire chiave sbagliata o nessun accesso al modello; 429 un
limite di frequenza; un provider lento rende lenta la pagina (`timeout_s` lo limita). Torna alla
linea simulata: la storia è la stessa.

### 4. FinOps: quanto è costato il lavoro, e cosa è stato buttato (3 minuti)

`magister costs` legge il registro di audit, verifica prima ogni run e mette a confronto il
costo con ciò che la linea ha consegnato ([FinOps](finops.it.md)). Aggiungi un altro run
simulato in cui il validator rimanda indietro il lavoro, poi confronta:

```powershell
magister demo data --persona hasty --out demo\hasty
magister costs report --db demo\careful\audit.db --db demo\hasty\audit.db --by station
magister costs report --db demo\careful\audit.db --db demo\hasty\audit.db --by line
magister costs recommend --db demo\careful\audit.db --db demo\hasty\audit.db
magister costs report --db demo-data\magister.db --key-file demo-data\identities\audit.key --by run
```

*Provato* (formato del rapporto `/2`, due run nuovi). **Aspettati**: `2 verified run(s)` e una
riga per stazione; per `retail_sales_consolidation/propose_rules`, `rework_usd` `0.00311` su
`spend_usd` `0.00992` (le regole rifiutate e il loro rifacimento). Nel rapporto `--by line` la
riga TOTAL riporta `delivered_outputs` `1` e `cost_per_output_usd` `0.01825`: il run careful ha
consegnato, il run hasty non ha consegnato nulla, quindi tutta la sua spesa conta come
`no_output_usd`. `recommend` elenca `fix_process_first` (su `profile`) e `low_delivery` sotto
"Recommendations", e `high_rework` su `propose_rules` (`rework_share=0.3135`) sotto "Signals
with too little evidence", ognuno con le sue evidenze e soglie. L'ultimo comando legge
il database della Control Room con la sua chiave; un run ancora fermo a un gate compare come
`OPEN` (numeri fin qui).

**Di'**: "il costo di una linea non è la bolletta del modello, è quanto hai pagato per ogni
risultato uscito dalla linea, e quanto per lavoro buttato. Ogni numero viene da una
catena verificata; una catena alterata non contribuisce nulla e fa uscire il comando con 2. I
run simulati mostrano il metodo, non i prezzi. Le raccomandazioni sono consigli con le loro
evidenze: decide una persona, Magister non applica nulla."

### 5. Caso d'uso 2: dal ticket alla pull request (5 minuti, Codespace)

**La storia**: il ticket `SHOP-142` chiede una modifica a un piccolo modulo di prezzi.

```
ticket ─ spec ─ [gate_spec] ─ patch ─ [gate_code] ─ sandbox_test ─ review ─ change_summary ─ [gate_release] ─ open_pr
```

```bash
env -i PATH="$PATH" HOME="$HOME" OTEL_SERVICE_NAME=magister-cli OTEL_TRACES_EXPORTER=otlp \
  OTEL_METRICS_EXPORTER=otlp OTEL_LOGS_EXPORTER=none OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf \
  OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 \
  opentelemetry-instrument magister demo sdlc --persona careful --workdir /tmp/sdlc-careful
```

(`env -i` lo avvia con un ambiente vuoto: nessun secret di Codespaces può arrivare ai check.)

*CI.* **Aspettati**:

```
· giulia approves at gate_spec
· giulia rejects at gate_code: The patch removes rounding to the cent; keep the quantize.
· giulia approves at gate_code
· giulia approves at gate_release
run run-...: completed, cost $0.006120
PR opened: /tmp/sdlc-careful/bitbucket_outbox
  SHOP-142: Orders of exactly 100.00 EUR get no discount  (magister/shop-142 -> main)
audit chain verified
```

**Di'**: "il validator ha rifiutato la prima patch perché toglieva l'arrotondamento al
centesimo. I check sono girati in un processo separato e il motore ha confrontato i risultati,
quindi una patch non può passare uscendo prima o falsando l'uguaglianza. A `gate_release` il
validator ha approvato il contenuto esatto della PR e il suo hash; `open_pr` l'ha ricostruito e
rifiuterebbe qualsiasi differenza." Mostra `/tmp/sdlc-careful/bitbucket_outbox/SHOP-142.pr.json`
(al posto di Bitbucket).

Poi il personaggio che approva tutto (stesso comando, `--persona rubberstamp --workdir
/tmp/sdlc-rs`). **Aspettati**: `failed`, `No PR opened.`, `station open_pr refused: refused:
acceptance checks failed; no PR is opened`, exit code 1, e le righe della demo "What stopped it"
e "What would not". Leggi ad alta voce le ultime due: sono il limite onesto di questa linea.

**Mostra** la traccia: Jaeger (porta 16686) → servizio `magister-cli` → l'ultima traccia:
`magister.run.advance`, uno span `magister.station <id>` per stazione, `magister.llm.call` con
modello e numero di token. **Di'**: "nella telemetria non finiscono mai prompt, risposte, token
o chiavi; la prova è la catena di audit."

> **Spazio: SDLC con un modello reale.** Di base l'SDLC pack rifiuta i modelli
> reali, perché il suo check esegue codice scritto dal modello come il tuo utente
> ([ADR 0011](adr/0011-sdlc-pack-change-request-to-pr.md)). L'[ADR 0014](adr/0014-sdlc-check-isolation-separate-user.md)
> (Accepted il 17-12-2026, integrato con la PR #19) aggiunge un'abilitazione esplicita per
> Linux.
>
> **Dillo chiaramente: è un confine di isolamento minimo.** I check girano come un utente del
> sistema operativo separato e senza privilegi (`magister-check`), con una regola del firewall
> che gli toglie la rete. **Non è un container, un namespace o una VM.** Tiene il codice
> controllato lontano dalle tue chiavi, dai tuoi file privati e dalla rete. **Non** gli
> impedisce di leggere i file leggibili da qualunque utente (quindi una patch può ancora
> leggere il file di check nel checkout e scrivere i casi a mano), di scrivere in `/tmp`, di
> vedere l'elenco dei processi o di raggiungere i socket Unix astratti, né di sfruttare un bug
> del kernel. Mostra l'elenco "What this guarantees, and what it does not" in
> [ADR 0014](adr/0014-sdlc-check-isolation-separate-user.md#what-this-guarantees-and-what-it-does-not) e nel
> [README dell'SDLC pack](../packs/sdlc/README.md#run-it-with-a-real-model-linux-opt-in).
>
> ```bash
> sudo bash packs/sdlc/scripts/setup-check-user.sh "$(id -un)"   # il devcontainer lo esegue all'avvio
> magister demo sdlc --persona careful --check-user magister-check
> magister demo sdlc --persona rubberstamp --check-user magister-check   # sempre exit 1, nessuna PR
> chmod 600 magister.models.yaml
> magister demo sdlc --live --provider anthropic --check-user magister-check   # budget 0,05 USD
> ```
>
> **Aspettati**: prima di caricare qualsiasi chiave, la demo dimostra il confine. Una sonda
> avviata come un check deve fallire nel leggere l'ambiente del motore, un file privato e il
> file dei modelli, nello scrivere nelle cartelle del motore e nell'aprire qualsiasi socket. Se
> una di queste riesce, la demo dice perché ed esce con 2, senza chiamare il modello. Il run
> dimostra di nuovo il confine alla prima stazione, prima di ogni check e **di nuovo subito
> prima che `open_pr` scriva la pull request**. Se lì fallisce, la PR viene rifiutata. Ogni
> prova è salvata come artefatto `isolation`, e `gate_release` ne mostra un riepilogo.
>
> **Senza la regola del firewall il run dal vivo viene sempre rifiutato: non c'è nessun
> override.** La regola richiede la capability `NET_ADMIN`, che il devcontainer chiede. **Non è
> stato verificato** se Codespaces la rispetti. Se non lo fa, la prova fallisce sulle sonde di
> rete, il rifiuto viene registrato come `station.failed` e questo segmento torna al run SDLC
> simulato qui sopra. La regola non sopravvive a un riavvio: riesegui la configurazione.

**Se non va**: su Windows la demo SDLC si ferma con `check runs need a POSIX host`: usa il
Codespace. Un secondo run nella stessa `--workdir` viene rifiutato di proposito ("a PR for
SHOP-142 is already in the outbox"; la demo stampa anche il percorso della PR precedente): usa
una cartella nuova.

### 6. Una terza linea, l'ampiezza dei casi d'uso e i limiti (3 minuti)

**Mostra** la linea delle specifiche ([README dello spec pack](../packs/spec/README.md)): una
richiesta di modifica diventa una specifica con requisiti numerati e criteri Given/When/Then; un
controllo deterministico rifiuta di pubblicarne una incompleta. Il codice scritto dal modello non
viene mai eseguito, quindi oggi gira su un modello reale anche su Windows.

```powershell
magister demo spec --workdir demo\spec
magister demo spec --persona rubberstamp --workdir demo\spec-rs
magister demo spec --live --provider groq --workdir demo\spec-live   # non eseguito; budget = caso peggiore, qui 0,90 USD
magister demo spec --sample CRM-58 --workdir demo\spec-it                              # la stessa storia in italiano
```

*I primi due provati.* **Aspettati**: `final status   completed`, la specifica pubblicata in
`demo\spec\outbox\SHOP-311.spec.md`, `model cost     $0.0177 over 4 calls`. Il run rubberstamp
esce con 1 e stampa il suo "What stopped it" (i controlli deterministici in `publish`) e "What
would not" (una specifica completa ma sbagliata). Il run dal vivo usa la stessa configurazione
dei modelli del segmento 3; qui non è stato eseguito (nessuna chiave).

**Mostra** la stessa lezione nel Control Room (scenario *Il validatore mette il timbro*): avvia
`change_request_spec` come marco, poi approva ogni gate come vera con la nota "ok". A
`gate_spec` la pagina avvisa prima del clic: *"il report `consistency` mostra N problema/i… se
approvi, `publish` rifiuterà"*. Approva lo stesso: l'esecuzione finisce con *"Non pubblicato: il
controllo `consistency` ha trovato 4 domande senza risposta, 1 requisito senza criterio e 2 TODO
rimasti nel testo. Approvare senza correggerli non supera il controllo deterministico."* Il testo
del motore resta sotto "Dettaglio tecnico".

**Da solo?** Avvia tu l'esecuzione e, a ogni gate, premi **Fai decidere vera (persona
simulata)** con *Timbro*: il motore decide come vera, il record dice che era simulata, e il
controllo ferma comunque l'esecuzione. Con *Attenta* respinge a `gate_spec` con i problemi del
report come nota. Lo scenario della Guida *Da solo alla tastiera* ti accompagna.

**Codici di uscita** di `magister demo data`, `pm` e `spec`: 0 pubblicato, oppure (run simulati
di data e pm) la storia della persona è finita come da copione; 1 fallito o respinto, oppure la
catena di audit non si verifica; 2 il modello dal vivo non si è potuto configurare; 3 l'Andon ha
fermato il run (budget, tetto del provider o una persona), niente pubblicato. Le demo simulate
escono con 0 quando è successo l'esito previsto dal copione della persona; spec e sdlc trattano
il rubber-stamp come 1. Con `--live` e senza `--budget-usd` il budget è il caso peggiore della
linea, stampato all'avvio (`worst case for this line: $X`). Per pm sono 1,80 USD con la
configurazione senza prezzi qui sopra, più del suo tetto di 1,00: pm dal vivo richiede un tetto
di almeno 1,80 USD, oppure una configurazione con i prezzi; altrimenti il tetto lo ferma
(uscita 3), per progetto.

**Mostra** [Casi d'uso](use-cases.it.md): la forma della linea di ciascuno, cosa è reale oggi,
cosa si sta costruendo in questa beta, cosa è pianificato. Il PM pack (stato settimanale
basato su un export in stile Jira) è su `main`: `magister demo pm`. Ce ne sono altri due, per
uno spazio più lungo:

> **SDD pack** (Codespace o Linux): `magister demo sdd --persona careful`, poi
> `--persona rubberstamp` (la pubblicazione rifiuta). **HR pack** (solo proposte, candidati
> sintetici, ogni sistema): `magister demo hr`, oppure `magister demo hr --lang it` per la storia
> in italiano. **DD pack** (tre agenti in parallelo, ogni sistema): `magister demo dd` mostra i tre
> revisori come corsie sovrapposte; `magister demo dd --chaos` li ferma tutti e tre all'Andon del
> budget a metà passo. Nel Control Room (`vendor_due_diligence`) il controllo delle citazioni
> della revisione tecnica fallisce a `gate_reviews`: rimanda indietro le revisioni (con la nota
> suggerita, o una persona prudente simulata) e ripartono tutte e tre. Per *vedere* tre schede
> accese insieme, rallenta il simulatore: `demo_pace_ms: 2000` nella configurazione del server
> di `magister serve --demo`, oppure `MAGISTER_DEMO_PACE_MS=2000` per la demo in container, e
> apri il Reparto in una seconda scheda prima di avviare la run. Ogni chiamata simulata aspetta
> davvero 2 secondi; i record di audit non cambiano. È spento per default e non ha effetto fuori
> dalla modalità demo.

**Di'** (da [Garanzie](guarantees.md)):

- Gate, decisioni legate agli hash, budget, catena di audit e controlli deterministici sono
  imposti dal codice. Una persona distratta può comunque approvare qualcosa che nessun
  controllo vede.
- Il check dell'SDLC non è una sandbox; solo la persona a `gate_code` ferma una patch malevola.
- La Control Room tiene lo stato dei run in memoria: un riavvio perde i run in corso (le loro
  catene di audit restano). Token statici; niente SSO; niente TLS proprio.
- Gli adapter per i modelli reali sono stati provati contro un server finto; ogni provider è non
  verificato finché `magister models check` non passa con la tua chiave.
- Beta. La [pagina sull'AI Act](ai-act.md) collega funzioni e obblighi; non è consulenza
  legale, e questi casi d'uso non sono stati valutati rispetto al regolamento.

## Se qualcosa non va

| Problema | Rimedio |
|---|---|
| Niente rete in sala | Tutto ciò che è simulato gira offline una volta installato. I segmenti con modello reale e Codespace richiedono la rete: passa alla storia simulata e mostra i `report.html` della prova (autosufficienti, si aprono offline). |
| `Activate.ps1` non si carica | `Set-ExecutionPolicy -Scope Process RemoteSigned`, poi riattiva. |
| `--demo` rifiutato | La modalità demo funziona solo su loopback: togli `--host` e `--allow-remote`, e rimuovi `public_origin` dalla configurazione. `no token in the demo tokens file matches` vuol dire che il file dei token non è quello da cui è stata scritta la configurazione: riesegui `python deploy\magister_demo.py config`, oppure ometti `--demo-tokens`. |
| Porta 8000 occupata | `magister serve` si ferma con `port 8000 is in use ...`: usa `magister serve ... --port 8001`, e apri `http://127.0.0.1:8001`. |
| `400 unexpected Host header`, o pulsanti di approvazione disattivati | Apri la pagina come `http://127.0.0.1:PORTA` o `http://localhost:PORTA`: il server accetta solo nomi di loopback, e la pagina ha bisogno di un contesto sicuro per calcolare gli hash. |
| Token rifiutato | Ristampali: `python deploy\magister_demo.py tokens` (stessa `MAGISTER_DEMO_DATA`). Se calcoli il digest di un token tuo in Windows PowerShell 5.1, non passarlo con una pipe a `magister serve --hash-token`: PowerShell aggiunge un byte-order mark e il digest viene sbagliato. Esegui `magister serve --hash-token` da solo (stampa un token nuovo e il suo digest). |
| `--out` rifiutato | Deve essere nuova, vuota o una cartella di una demo precedente: scegli un altro nome. |
| Il modello reale fallisce o è lento | Usa la linea simulata; la storia è la stessa. |
| Codespace non pronto | Esegui il caso d'uso 2 da una macchina Linux o macOS, o da WSL, dopo lo stesso `pip install`. Oppure mostra il log CI del job `demo-stack`, che esegue entrambi i personaggi SDLC a ogni pull request. |
| Jaeger non mostra nulla | Aspetta 10 secondi (batch), ricarica, riscegli il servizio. La demo funziona anche senza. |
| Ripartire da zero (Windows) | Ferma il server e cancella `demo-data\` e `demo\`: con loro vanno token, chiave di audit, database di audit e registro della spesa. |

## Facoltativo: lo stack Docker

> **Un'immagine per la demo, non per la produzione.** `deploy/Dockerfile` e
> `deploy/compose.yaml` servono a far girare questa demo su un portatile o in CI: identità demo
> generate al primo avvio, un inoltro di porta, niente TLS, niente firma dell'immagine né SBOM,
> nessun processo di rilascio. Non usarli per servire utenti reali.

Per chi ha Docker (non serve per questa demo): `deploy/compose.yaml` avvia con un comando la
Control Room, un OpenTelemetry Collector e Jaeger, con le demo da riga di comando nella stessa
immagine. La CI lo costruisce ed esegue entrambi i casi d'uso a ogni pull request.

```bash
docker compose -f deploy/compose.yaml up --build -d
docker compose -f deploy/compose.yaml exec controlroom magister-demo tokens
docker compose -f deploy/compose.yaml run --rm cli demo sdlc --workdir /data/demos/sdlc-1
```

Ogni porta è pubblicata solo su `127.0.0.1`. Il server ascolta su `127.0.0.1` dentro il suo
container (rifiuta qualunque altro indirizzo senza un proxy TLS), e un inoltro `socat` nello
stesso namespace di rete gli porta la porta pubblicata; il controllo del server su `Host` resta
attivo. Token e chiave di audit vengono creati nel volume al primo avvio; le impostazioni
facoltative sono in `deploy/.env.example` (da copiare nel `deploy/.env` ignorato da git). I
modelli reali restano spenti se non imposti `MAGISTER_DEMO_LIVE_PROVIDER`, e la chiave arriva
solo dalla tua shell. Il servizio `cli` non riceve chiavi. Jaeger è stato preferito a Grafana
LGTM perché è un'immagine piccola che parte in pochi secondi e alla demo basta aprire una
traccia; le metriche le espone il collector in formato testo Prometheus sulla porta 8889.
