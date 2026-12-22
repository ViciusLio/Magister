# Magister

> **Gli agenti fanno girare la linea. Gli umani tengono la corda.**

Magister è un motore Python open source per **linee di fabbrica di agenti**: descrivi il lavoro
come una linea di stazioni (codice, agenti AI, ispettori, gate), e più agenti possono lavorare
nello stesso momento.

- **Le persone decidono ai gate.** Il motore si ferma a un gate finché una persona approva,
  modifica o rimanda indietro il lavoro. Nessun output AI non approvato da un gate può
  raggiungere un passaggio che scrive o invia.
- **Separazione dei compiti.** Chi avvia una run non può approvarla; nessuno approva la propria
  modifica.
- **Budget sul caso peggiore.** Il motore calcola prima dell'avvio il massimo che una run può
  costare, e l'Andon la ferma prima che una chiamata al modello possa superare il budget.
- **Un registro di audit a catena di hash.** Ogni passaggio, chiamata al modello e decisione sta
  in un registro a prova di manomissione che `magister audit verify` controlla.
- **Osservabile e mappato sull'AI Act** (una mappatura, non una certificazione, e senza
  revisione legale: [AI Act](docs/ai-act.md), in inglese).

🇬🇧 [Read in English](README.md) · 🎞️ [Presentazione per chi non è sviluppatore (IT/EN)](https://viciuslio.github.io/Magister/) · 📖 [Glossario](docs/glossary.it.md) · 🧭 [Indice della documentazione](docs/README.md) (in inglese)

> **Stato: beta (0.1.0b1). Non è pronto per la produzione.** Magister **non è su PyPI** e non è
> prevista una release: si installa da questo repository, come sotto, oppure si apre in un
> GitHub Codespace. **Il modello è simulato di default**: tutte le demo qui sotto girano offline
> con un modello e persone simulati. I provider reali sono supportati con la tua chiave
> (su richiesta, a pagamento); le prove con un provider vero finora sono la demo dati e la linea di due
> diligence, solo su Anthropic ([relazione](docs/real-provider-test.md), in inglese). Cosa impone il
> motore, e cosa no, è nelle [garanzie](docs/guarantees.md) (in inglese); cosa manca prima della
> produzione è nella [checklist per la produzione](docs/production-readiness.it.md).

## Scrivi la tua linea, in 10 minuti

La via più recente: descrivi una linea in YAML, senza Python e senza un pack, e falla girare sul
modello simulato.

```
magister new line greet
magister check greet.line.yaml
magister run greet.line.yaml --as alice --input request="Pianifica l'uscita del team"
```

Una persona decide al gate, il motore controlla la linea quando la carica e ogni passaggio va nel
registro di audit. [La tua prima linea in 10 minuti](docs/first-line.it.md) la percorre passo
passo. Una linea può anche ricevere file all'avvio di una run (testo, Markdown, CSV, xlsx, docx,
pdf): [Input di una run](docs/run-inputs.it.md), e un esempio solo YAML che fa il triage di un
documento caricato, [examples/document-triage](examples/document-triage/README.it.md).

## Quattro demo da vedere per prime

Installa una volta (vedi [Avvio rapido](#avvio-rapido-la-demo-guidata-10-minuti-offline-senza-chiavi-api)), poi:

| Demo | Comando | Cosa vedi |
|---|---|---|
| **Due diligence su un fornitore**: tre agenti in parallelo | `magister demo dd` | Tre revisori (legale, finanziario, tecnico) leggono **nello stesso momento** un fascicolo sintetico; una persona approva le revisioni, un controllo nel codice verifica ogni citazione, e solo dopo il rapporto viene archiviato. Caso d'uso: [agenti in parallelo](docs/usecases/parallel-agents.it.md) · [pack](packs/dd/README.md) |
| **La stessa, con un controllo automatico prima della persona** | Control Room, linea `vendor_due_diligence_evaluated` | Prima che il gate si apra, il codice controlla le citazioni di ogni revisione e rimanda una revisione sbagliata al suo revisore una volta, con le note. La persona vede ogni tentativo. Filtra, non approva mai, ed è codice, non un giudice AI. [Il valutatore](docs/evaluator.it.md) |
| **La fabbrica che ha costruito Magister**: un master e ondate di worker | `magister demo factory` | Un master pianifica una modifica software a round; worker di specifica, codice, test e revisione girano in ondate parallele; un supervisore controlla ogni ondata; un Architetto decide ai gate. **La linea scrive i test ma non li esegue**, e finisce in una proposta di pull request in una cartella locale, non in una pull request vera. Caso d'uso: [la fabbrica](docs/usecases/factory-that-built-magister.it.md) · [pack](packs/sdlc/README.md#the-factory-that-built-magister-orchestrated_change) |
| **Dati retail**: consolidamento vendite giornaliero | `magister demo data` | La prima linea, con un validatore che può essere attento o distratto (`--persona rubberstamp`): un errore piazzato apposta viene trovato da un controllo deterministico e l'ultimo passaggio si rifiuta di pubblicare. Caso d'uso: [vendite retail](docs/use-cases.it.md) · [pack](packs/data/README.md) |

Ogni comando stampa il suo esito e scrive un registro di audit che puoi controllare con
`magister audit verify`. Le stesse linee girano nella Control Room, nel browser, con le persone
ai gate, che possono essere avvisate che un gate le aspetta con un webhook firmato
([Notifiche](docs/hooks.it.md)).

## Avvio rapido: la demo guidata (10 minuti, offline, senza chiavi API)

Servono Python 3.10 o successivo e git. La demo guidata è la Control Room nel browser, con una
guida che spiega ogni passaggio in parole semplici (10 minuti, offline, senza chiavi API).

**Windows (PowerShell)**

```powershell
git clone https://github.com/ViciusLio/Magister
cd Magister
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[server,documents]" -e packs/data -e packs/spec -e packs/pm -e packs/dd -e packs/sdlc
$env:MAGISTER_DEMO_DATA = "$PWD\demo-data"
.venv\Scripts\python deploy\magister_demo.py config
.venv\Scripts\python deploy\magister_demo.py tokens
.venv\Scripts\magister serve --demo --demo-tokens demo-data\identities\tokens.json --config demo-data\config\server.yaml --db demo-data\magister.db
```

**Linux e macOS**

```bash
git clone https://github.com/ViciusLio/Magister && cd Magister
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[server,documents]" -e packs/data -e packs/spec -e packs/pm -e packs/dd -e packs/sdlc
export MAGISTER_DEMO_DATA="$PWD/demo-data"
python deploy/magister_demo.py config
python deploy/magister_demo.py tokens
magister serve --demo --demo-tokens demo-data/identities/tokens.json --config demo-data/config/server.yaml --db demo-data/magister.db
```

`config` scrive la configurazione del server per quattro persone della demo (anna, architetta;
vera e hugo, validatori; marco, gestore), e `tokens` stampa i loro token di accesso. L'ultimo
comando avvia la **Control Room** solo sul tuo computer, in modalità demo: è sempre visibile una
fascia rossa *DEMO, not for real use*.

Poi apri <http://127.0.0.1:8000/visual#/guide>, incolla il token di anna, scegli lo scenario
**Da solo alla tastiera**, avvia una run dalla pagina Esecuzioni e segui la guida. A ogni gate
premi **Fai decidere vera (persona simulata)**: non puoi approvare la tua run, quindi decide una
seconda persona simulata, e la catena di audit registra che era simulata.

Solo da riga di comando, senza browser (5 minuti): le demo della tabella qui sopra, poi

```powershell
magister audit verify --db demo-run/audit.db
```

dopo `magister demo data --persona rubberstamp --out demo-run`. (Su Windows usa
`.venv\Scripts\magister` se l'ambiente non è attivato.) La run finisce `failed`, l'esito atteso
per quella persona, quindi il comando esce con 0.

**Dove sono i documenti:** l'[indice della documentazione](docs/README.md) (in inglese) è
organizzato per tipo di lettore. [Getting started](docs/getting-started.md) ha ogni
installazione e ogni comando; il [copione della demo](docs/demo.it.md) serve a presentarla;
[modelli per stazione](docs/models.it.md) spiega come usare la tua chiave API;
[La tua prima linea in 10 minuti](docs/first-line.it.md) costruisce una linea in YAML, senza Python. Stai valutando
Magister per il tuo team? Parti dalla [Guida per chi valuta](docs/evaluate.it.md).

## Non ancora costruito

- Un **master AI** per le linee orchestrate (il master della fabbrica è codice deterministico) e
  un **giudice AI** per il valutatore ([ADR 0025](docs/adr/0025-orchestrated-lines-master-and-workers.md),
  [ADR 0027](docs/adr/0027-automatic-evaluator-before-the-gate.md)).
- L'esecuzione dei test della fabbrica in un sandbox, e una variante della fabbrica con modelli reali.
- Adattatori per chat per le notifiche (Slack, Teams) e l'identità di chi approva in esse
  ([ADR 0029](docs/adr/0029-observer-hooks.md)); la conservazione dei file caricati
  ([ADR 0026](docs/adr/0026-run-inputs-and-document-triage.md)): per ora carica solo documenti
  sintetici o tuoi.

L'elenco completo è nella [roadmap](docs/ROADMAP.md).

## Come funziona, in un'immagine

```
ingest ─ profile ─ [ GATE ] ─ regole ─ [ GATE ] ─ transform ─ reconcile ─ … ─ [ GATE ] ─ pubblica
 tool     agente    umano     agente    umano      tool        tool                umano    tool
```

- **I gate sono strutturali.** Il motore rifiuta, già quando la carica, una linea che lascia
  arrivare output AI non approvato a un passaggio che scrive o invia.
- **Stazioni in parallelo** ([ADR 0016](docs/adr/0016-parallel-stations-in-one-run.md)): i membri
  di un gruppo girano insieme, ognuno con la sua quota di budget, in un'unica catena di audit.
- **Linee orchestrate** ([ADR 0025](docs/adr/0025-orchestrated-lines-master-and-workers.md)): un
  master assegna lavoro a worker di tipi dichiarati entro limiti dichiarati; parlano solo
  attraverso il master. Vedi [Linee orchestrate](docs/orchestration.it.md).
- **Andon.** Una persona può fermare una run o tutte; il motore ferma una run anche da solo sul budget.
- **Registro a prova di manomissione** e tracce e metriche **OpenTelemetry**.

Le parole in grassetto sono spiegate nel [Glossario](docs/glossary.it.md).

## Casi d'uso oggi

Il motore non conosce alcun dominio. Ogni caso d'uso è un **pack** con la sua linea.

| Caso d'uso | Pack | Stato | Nella demo | Con un modello reale |
|---|---|---|---|---|
| Due diligence su un fornitore, tre agenti in parallelo | `packs/dd` | su `main`; fascicolo sintetico | modello e persone simulati | su richiesta, con la tua chiave (`--live`); caso peggiore circa 5,33 $ su Anthropic |
| La fabbrica che ha costruito Magister (master e worker) | `packs/sdlc`, linea `orchestrated_change` | su `main`; master deterministico; test scritti, non eseguiti | modello e persone simulati | non ancora disponibile |
| Consolidamento vendite giornaliero (dati) | `packs/data` | su `main` | modello e persone simulati | su richiesta, con la tua chiave (`--live`) |
| Dalla richiesta di modifica alla specifica approvata | `packs/spec` | su `main` | modello e persone simulati | su richiesta, con la tua chiave (`--live`) |
| Stato settimanale di progetto e registro RAID | `packs/pm` | su `main` | modello e persone simulati | su richiesta, con la tua chiave (`--live`) |
| Dalla richiesta di modifica alla pull request (SDLC) | `packs/sdlc` | su `main`; solo Linux (altrove un Codespace) | modello e persone simulati | opzione per Linux: i check girano come utente separato senza rete ([ADR 0014](docs/adr/0014-sdlc-check-isolation-separate-user.md)) |
| Costo per output consegnato (FinOps) | core: `magister costs` | su `main` | legge il registro | non applicabile |
| [Segni vitali di una linea](docs/vitals.it.md): esiti, run aperte, attese ai gate, fermate | core: `magister vitals` | su `main` | legge il registro | non applicabile |
| Sviluppo guidato dalle specifiche, governato (SDD) | `packs/sdd` | su `main`; solo Linux (altrove un Codespace) | modello e persone simulati | rifiutato oggi |
| Selezione del personale, solo proposte (HR) | `packs/hr` | su `main`; solo demo, candidati sintetici | modello e persone simulati | su richiesta, con la tua chiave (`--live`); non per candidati veri |
| Dalla richiesta al preventivo alla bozza di contratto | commerciale | pianificato, non iniziato | | |

"Su richiesta, con la tua chiave" vuol dire che il codice esiste e i suoi test girano contro un
finto server locale; a parte la demo dati e la linea di due diligence, in questo progetto
nessuno ha fatto girare queste linee contro un provider vero. In tutte le demo le persone ai
gate sono personaggi scriptati; nella [Control Room](docs/control-room.md) sono persone vere.
Dettagli: [Casi d'uso](docs/use-cases.it.md).

## Documentazione

| | |
|---|---|
| [Indice della documentazione](docs/README.md) | per tipo di lettore (in inglese) |
| [La tua prima linea](docs/first-line.it.md) · [Input di una run](docs/run-inputs.it.md) · [Valutatore](docs/evaluator.it.md) · [Notifiche](docs/hooks.it.md) | le funzioni più recenti |
| [Per chi arriva da Kiro o da Claude Code](docs/coming-from-kiro-or-claude-code.it.md) | come si corrispondono le idee; dove sono migliori |
| [Glossario](docs/glossary.it.md) · [Concepts](docs/concepts.md) | le parole di Magister, in parole semplici |
| [Getting started](docs/getting-started.md) | installazione, tutte le demo, tutti i comandi |
| [La tua prima linea in 10 minuti](docs/first-line.it.md) | una linea in YAML, eseguita da riga di comando |
| [Guarantees](docs/guarantees.md) | cosa impone il motore e cosa no |
| [Decisioni di architettura](docs/adr/) | perché è stata presa ogni decisione di progetto |
| [Roadmap](docs/ROADMAP.md) · [Changelog](CHANGELOG.md) | a che punto è e dove va |

## Sviluppo

```bash
pip install -e ".[server,documents]" -e packs/data -e packs/spec -e packs/pm -e packs/sdlc
pip install pytest pytest-cov ruff mypy opentelemetry-sdk types-PyYAML httpx
ruff check . && ruff format --check . && mypy && pytest
```

Su Windows i test che richiedono POSIX o Linux (i controlli dell'SDLC, il recupero del registro di
spesa dopo un crash) vengono saltati con un motivo, e `mypy --platform linux` controlla il
codice come fa la CI (lì `mypy` da solo segnala chiamate solo POSIX come `fcntl.flock`); vedi
[Getting started](docs/getting-started.md#supported-platforms). Regole per chi contribuisce,
persona o modello AI: [AGENTS.md](AGENTS.md), [CONTRIBUTING.md](CONTRIBUTING.md),
[SECURITY.md](SECURITY.md).

## Licenza

Apache-2.0. Vedi [LICENSE](LICENSE). Il core e i pack di riferimento sono open source; gli
eventuali moduli enterprise sono distribuiti a parte.
