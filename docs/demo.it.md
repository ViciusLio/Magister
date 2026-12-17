# Copione della demo

[English](demo.md)

Una demo dal vivo di 20-25 minuti dei due casi d'uso di Magister, da un solo stack Docker
Compose:

1. **Data Factory**: export sintetici di vendite retail diventano un dataset pubblicato, con
   persone che decidono a tre gate nella Control Room (data pack, `retail_sales`).
2. **Dalla richiesta di modifica alla pull request**: un ticket diventa una PR, con una persona
   che approva specifica, codice e rilascio (SDLC pack, `magister demo sdlc`).

Di default tutto gira offline su modelli simulati: nessuna chiave API, nessun costo. Un modello
reale è un'opzione solo per il caso d'uso 1.

## Lo stack

`deploy/compose.yaml` avvia quattro container, tutti pubblicati solo su `127.0.0.1`:

| Servizio | Cos'è | Indirizzo |
|---|---|---|
| `controlroom` | `magister serve` con le linee del data pack; database di audit, registro della spesa, token e chiave di audit nel volume `magister-data` | <http://127.0.0.1:8000> |
| `controlroom-port` | `socat` nel namespace di rete della Control Room: inoltra la porta pubblicata al server (vedi sotto) | |
| `otel-collector` | OpenTelemetry Collector (contrib 0.167.0): riceve OTLP, manda le tracce a Jaeger, espone le metriche | <http://127.0.0.1:8889/metrics> |
| `jaeger` | Jaeger 2.23.0 all-in-one, tracce in memoria | <http://127.0.0.1:16686> |

Un quinto servizio, `cli`, parte solo su richiesta (`docker compose run --rm cli ...`): la stessa
immagine con il comando `magister`, per le demo da riga di comando e le verifiche di audit.

**Perché Jaeger e non Grafana LGTM.** Alla demo serve una cosa sola da un visualizzatore: aprire
la traccia di un run e mostrare stazioni e chiamate al modello. Jaeger lo fa con un'immagine
piccola che parte in pochi secondi, senza login né dashboard da preparare; Grafana LGTM
all-in-one pesa diverse volte tanto da scaricare (un rischio col Wi-Fi delle conferenze) e
avvia cinque processi per metriche e log che la demo guarda solo di sfuggita. Le metriche ci
sono comunque: il collector le espone in formato testo Prometheus sulla porta 8889. Passare a
LGTM in seguito vuol dire cambiare un exporter in `deploy/otel-collector.yaml`.

**Come si pubblica la porta senza indebolire il controllo sul bind.** `magister serve` rifiuta
di ascoltare su indirizzi che non siano di loopback, a meno che sia configurato un proxy TLS
(`--allow-remote` con un'origine pubblica `https://`). Lo stack mantiene la regola: il server
ascolta su `127.0.0.1:8000` dentro il suo container e `controlroom-port` gli inoltra la porta
8080 del container; Docker pubblica la 8080 solo sul `127.0.0.1` dell'host. Quindi la pagina è
raggiungibile dalla tua macchina e non dalla rete. Il server risponde comunque `400` a ogni
`Host` che non sia un nome di loopback: aprila come `http://127.0.0.1:8000` o
`http://localhost:8000` (sono anche contesti sicuri, che servono alla pagina per calcolare gli
hash di ciò che approvi). Gli altri container dello stack possono raggiungere la porta 8080 e
subiscono lo stesso controllo su `Host`. L'inoltro è una soluzione da demo: per un uso
condiviso metti davanti un proxy TLS, come spiega [la pagina della Control Room](control-room.md#on-a-phone).

**Identità.** Al primo avvio la Control Room crea quattro persone demo, ognuna con un token
casuale: `anna` (architect), `vera` e `hugo` (validator), `marco` (manager). Token e chiave HMAC
della catena di audit stanno nel volume (permessi 600); la configurazione del server contiene
solo i digest SHA-256. Per usare token tuoi, copia `deploy/.env.example` in `deploy/.env`
(ignorato da git) e compila `MAGISTER_DEMO_TOKEN_*`. L'immagine non contiene segreti.

**I modelli reali restano spenti** finché non li abiliti (ADR 0010): senza
`MAGISTER_DEMO_LIVE_PROVIDER` la configurazione del server non ha `live_lines` e il server
ospita solo linee simulate. L'SDLC pack rifiuta comunque i modelli reali. Il servizio `cli` non
riceve mai una chiave: i check dell'SDLC eseguono codice approvato che potrebbe leggere il suo
ambiente.

## Prima che arrivi il pubblico (10 minuti, serve la rete)

Docker Desktop (Windows, macOS) o Docker Engine con il plugin Compose (Linux). Dalla radice del
repository:

```bash
docker compose -f deploy/compose.yaml build             # circa 2 minuti la prima volta
docker compose -f deploy/compose.yaml pull otel-collector jaeger
docker compose -f deploy/compose.yaml up -d
docker compose -f deploy/compose.yaml ps                # controlroom: healthy
docker compose -f deploy/compose.yaml exec controlroom magister-demo tokens
```

Per scrivere meno, imposta `COMPOSE_FILE=deploy/compose.yaml` (PowerShell:
`$env:COMPOSE_FILE = "deploy/compose.yaml"`); i comandi seguenti lo danno per fatto.

Poi:

- Apri <http://127.0.0.1:8000> ed entra come **anna** (architect).
- Apri <http://localhost:8000> in **un altro browser o in una finestra privata** ed entra come
  **vera** (validator). `127.0.0.1` e `localhost` sono origini diverse, quindi le due sessioni
  non condividono il cookie.
- Apri <http://127.0.0.1:16686> (Jaeger).
- Fai una prova di entrambe le demo da riga di comando (sotto), così immagine e cartelle sono
  pronte.
- Facoltativo, modello reale: vedi [Caso d'uso 1 con un modello reale](#facoltativo-un-modello-reale).

## Il copione

### 0. Apertura (2 minuti)

> "Magister fa girare linee di agenti AI come una fabbrica fa girare una linea di produzione.
> Gli agenti lavorano; le persone tengono la corda. Tre ruoli umani: l'architect definisce la
> linea, il validator decide ai gate, il manager guarda i costi e può fermare tutto. Ogni passo
> finisce in un registro di audit concatenato con hash. Vi mostro due linee: una pipeline di
> dati e una modifica al codice."

Mostra i quattro container (`docker compose ps`) e, come anna, la schermata Lines: le stazioni
di `retail_sales`, con i tre gate evidenziati.

### 1. Caso d'uso 1: la Data Factory (11 minuti)

**La storia.** Tre filiali mandano export giornalieri di vendite con i soliti difetti (codifiche,
formati di data, virgola decimale, duplicati). I resi sono importi negativi, e sono legittimi.
Le prime regole di pulizia dell'agente nascondono un errore: la regola R5 scarta tutte le righe
negative, e così il fatturato risulta gonfiato.

**1a. Un validator attento (6 minuti).**

1. Come anna, in Runs, avvia un run di `retail_sales`. Indica il chip "simulated model".
2. Come vera, apri Approvals. A `gate_profile` mostra il report di qualità dei dati, chi l'ha
   prodotto e i due SHA-256: quello registrato dal motore e quello calcolato dalla pagina.
   Approva.
3. A `gate_rules` leggi le regole ad alta voce e trova R5. Rifiuta con una nota che dica che le
   righe negative **are refunds** (sono resi), per esempio: *"R5 is wrong: the negative rows are
   refunds, keep them and flag them."* (L'agente simulato rivede le regole solo se la nota
   contiene "are refunds", in inglese.)
4. L'agente propone regole riviste (R5 diventa `flag_refunds`). Approvale.
5. A `gate_publish` mostra il verdetto dell'ispettore, etichettato **AI-generated, advisory**
   (consultivo), e l'elenco "After approval, these steps act on the world". Approva: il dataset
   viene pubblicato.
6. Come anna, apri il run: costo per stazione, la timeline dalla catena di audit e la verifica
   di audit ricalcolata dal server. Di': *"la decisione è legata ai byte esatti che vera ha
   visto: se il contenuto fosse cambiato, il motore l'avrebbe rifiutata."*

**1b. Un validator che approva tutto, e il controllo che non dipende dalle persone (3 minuti).**

Avvia un secondo run di `retail_sales` come anna e, come vera, approva ogni gate senza leggere,
R5 compresa. `reconcile` rilegge gli export grezzi con gli schemi noti del pack, trova i resi
scartati, e `catalogue` rifiuta di pubblicare: il run finisce `failed`, non si pubblica nulla.
La stessa storia con un comando, per confronto:

```bash
docker compose run --rm cli demo data --persona careful --out /data/demos/careful
docker compose run --rm cli demo data --persona rubberstamp --out /data/demos/rubberstamp
```

Il primo finisce `completed`; il secondo `failed` a `catalogue`. Entrambi escono con 0: l'exit
code della demo dei dati dice se il run è finito come la storia del personaggio prevede (vedi il
README del pack).

**1c. Il registro di audit (1 minuto).**

```bash
docker compose run --rm cli audit verify --db /data/demos/careful/audit.db --require-sealed
docker compose run --rm cli audit verify --db /data/magister.db --key-file /data/identities/audit.key
```

Il primo verifica la catena del run da riga di comando; il secondo verifica tutti i run della
Control Room con la sua chiave HMAC. Di': *"chiunque abbia la chiave può ricalcolare la catena;
un record modificato o cancellato la rompe."*

**1d. Una traccia (1 minuto).** In Jaeger scegli il servizio `magister-control-room` (o
`magister-cli` per i run da riga di comando) e apri una traccia: `magister.run.advance`, uno
span `magister.station <id>` per stazione, gli span `magister.llm.call` con modello e numero di
token. Di': *"nella telemetria non finiscono mai prompt, risposte, token o chiavi. La telemetria
serve al monitoraggio; la prova è la catena di audit."* Metriche:
<http://127.0.0.1:8889/metrics>, le righe che iniziano con `magister_`.

#### Facoltativo: un modello reale

Solo se l'hai preparato, e solo con la tua chiave. Prima di `up`:

```bash
export GROQ_API_KEY=...                      # PowerShell: $env:GROQ_API_KEY = "..."
MAGISTER_DEMO_LIVE_PROVIDER=groq docker compose up -d   # oppure impostalo in deploy/.env
```

La Control Room ospita allora anche `retail_sales_live`, avviabile solo da un manager o da un
architect, dopo un secondo clic che mostra provider, modello e budget. Se la chiave manca, il
server non parte proprio. Non ci sono prezzi configurati, quindi ogni chiamata è addebitata al
suo tetto: l'Andon sul budget funziona, e il costo mostrato è un limite superiore, non la
fattura. Un modello reale non è detto che ripeta l'errore di R5. Imposta anche un limite di
spesa nella console del provider.

### 2. Caso d'uso 2: dalla richiesta di modifica alla pull request (7 minuti)

**La storia.** Il ticket `SHOP-142` chiede una modifica a un piccolo modulo di prezzi. La linea:

```
ticket ─ spec ─ [gate_spec] ─ patch ─ [gate_code] ─ sandbox_test ─ review ─ change_summary ─ [gate_release] ─ open_pr
```

**2a. Attento (4 minuti).**

```bash
docker compose run --rm cli demo sdlc --persona careful --workdir /data/demos/sdlc-careful
```

Segui il log stampato: la specifica è approvata a `gate_spec`; a `gate_code` il validator
rifiuta la prima patch perché toglie l'arrotondamento al centesimo; la seconda patch passa
`gate_code`; i check girano in un processo separato e il motore confronta i risultati; la
revisione AI è consultiva; a `gate_release` il validator approva il contenuto esatto della PR e
il suo hash; `open_pr` lo ricostruisce e scrive `bitbucket_outbox/SHOP-142.pr.json` (al posto di
Bitbucket). Rilancia lo stesso comando: la seconda PR per lo stesso ticket viene rifiutata
invece di sovrascrivere la prima.

**2b. Approva tutto (2 minuti).**

```bash
docker compose run --rm cli demo sdlc --persona rubberstamp --workdir /data/demos/sdlc-rubberstamp
```

Il validator approva ogni gate, compresa la patch che toglie l'arrotondamento. I check
falliscono, e `open_pr` rifiuta un check fallito qualunque cosa abbiano detto i gate: nessuna
PR, exit code 1. Leggi le righe che la demo stampa sotto "What stopped it" e "What would not".

**2c. Perché in un container (1 minuto).** I check eseguono il codice approvato come l'utente
corrente. Hanno bisogno di un sistema POSIX, che il container fornisce su qualunque host, e il
container li tiene lontani dai tuoi file e dalle tue chiavi (il servizio `cli` non ne ha). Non è
comunque una sandbox (ADR 0011), ed è per questo che l'SDLC pack rifiuta i modelli reali.

### 3. Limiti: cosa dire (3 minuti)

Usa [Garanzie](guarantees.md) come traccia; di' a voce alta:

- Gate, decisioni legate agli hash, catena di audit e controlli deterministici sono **imposti
  dal codice**. Una persona distratta può comunque approvare una cosa sbagliata che nessun
  controllo vede ([A human can still be careless](guarantees.md#a-human-can-still-be-careless)).
- Il check dell'SDLC **non è una sandbox**: una patch malevola può barare da fuori dal processo,
  e la ferma solo la persona a `gate_code`.
- La Control Room tiene lo stato dei run in memoria: riavviare il server perde i run in corso
  (le loro catene di audit restano e si verificano). Token statici; niente SSO, niente TLS
  proprio.
- Gli adapter per i modelli reali sono stati provati contro un server finto; ogni provider è
  non verificato finché `magister models check` non passa con la tua chiave.
- Pre-alpha (0.0.x). La [pagina sull'AI Act](ai-act.md) collega funzioni e obblighi; non è
  consulenza legale né una certificazione, e questi casi d'uso non sono stati valutati
  rispetto al regolamento.

### 4. Domande (il tempo che resta)

## Se qualcosa non va

| Problema | Piano B |
|---|---|
| Docker non installato o non parte | Usa un ambiente virtuale Python (sotto). Il caso d'uso 2 richiede Linux, macOS o WSL. |
| Niente rete in sala | Fai build e pull prima (vedi sopra). Per portare le immagini su un'altra macchina: `docker save magister-demo:local otel/opentelemetry-collector-contrib:0.167.0 jaegertracing/jaeger:2.23.0 -o magister-demo.tar`, poi `docker load -i magister-demo.tar`. |
| Porta 8000, 16686, 8889 o 4318 occupata | Imposta `MAGISTER_PORT`, `JAEGER_PORT`, `METRICS_PORT`, `OTLP_HTTP_PORT` in `deploy/.env`. |
| `400 unexpected Host header` | Apri la pagina come `http://127.0.0.1:PORTA` o `http://localhost:PORTA`, non col nome o l'IP della macchina. |
| Pulsanti di approvazione disattivati | La pagina non è in un contesto sicuro: stessa soluzione di sopra. |
| Token persi | `docker compose exec controlroom magister-demo tokens`. |
| Jaeger non mostra nulla | Aspetta 5-10 secondi (batch), ricarica, riscegli il servizio. Le tracce sono in memoria: riavviare `jaeger` le cancella. La demo funziona anche senza. |
| Il modello reale fallisce o è lento | Usa la linea simulata `retail_sales`: la storia è la stessa. |
| Ripartire da zero | `docker compose down -v` cancella il volume: database di audit, registro della spesa, token e chiave. |

**Senza Docker** (Python 3.10 o successivo):

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[server]" -e packs/data -e packs/sdlc
magister demo data --persona careful
magister demo data --persona rubberstamp
magister demo sdlc --persona careful                   # solo Linux, macOS o WSL
```

e la Control Room come in [Control Room, Run it](control-room.md#run-it). Le tracce richiedono
allora un SDK tuo ([Observability](observability.md)); con il collector dello stack acceso,
qualunque processo sull'host può mandare OTLP/HTTP a `http://127.0.0.1:4318`.

Se non parte proprio nulla, mostra un `report.html` prodotto durante la prova
(`docker compose cp controlroom:/data/demos/careful/report.html .`): è autosufficiente e si
apre offline.
