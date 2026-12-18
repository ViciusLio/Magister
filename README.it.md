# Magister

> **Gli agenti fanno girare la linea. Gli umani tengono la corda.**

Magister è un framework Python open source per gestire **fabbriche di agenti AI sotto controllo
umano**: descrivi il lavoro come una linea di produzione, gli agenti svolgono i passaggi e il
motore si ferma ai **gate**, dove una persona deve decidere prima che qualcosa venga scritto o
inviato. Ogni passaggio, chiamata al modello e decisione finisce in un registro a prova di
manomissione, che puoi verificare con un solo comando.

**Per chi è:** per i team che vogliono far fare lavoro vero agli agenti AI ma hanno bisogno che
una persona approvi i risultati, di un limite di spesa che regge davvero e di un registro che
mostri chi ha deciso cosa e su quali evidenze. Quindi responsabili tecnici, team dati e
operations, e chi risponde della conformità (EU AI Act, audit).

🇬🇧 [Read in English](README.md) · 🎞️ [Presentazione per chi non è sviluppatore (IT/EN)](https://viciuslio.github.io/Magister/) · 📖 [Glossario](docs/glossary.it.md)

**Stai valutando Magister per il tuo team?** Parti dalla [Guida per chi valuta](docs/evaluate.it.md)
([English](docs/evaluate.md)): un percorso di 30 minuti nella demo, cosa osservare, e un
[modulo per il riscontro](https://github.com/ViciusLio/Magister/issues/new?template=evaluation-feedback.yml).

> **Stato: beta (0.1.0b1). Non è pronto per la produzione.** Magister non è pubblicato su
> PyPI: si installa da questo repository, come sotto, oppure si apre il repository in un GitHub
> Codespace o nel suo devcontainer. I provider di modelli reali sono supportati,
> ma sono stati provati solo contro un finto server locale, non contro un provider vero. Tutte
> le demo qui sotto girano offline con un modello simulato e persone simulate. Cosa impone oggi
> il motore, e cosa no, è nella [pagina delle garanzie](docs/guarantees.md) (in inglese); cosa
> manca prima della produzione è nella [checklist per la produzione](docs/production-readiness.it.md).

## Avvio rapido: la demo guidata (10 minuti, offline, senza chiavi API)

La prima cosa da provare è la **demo guidata**: la Control Room nel browser, con una guida che
spiega ogni passaggio in parole semplici. Servono Python 3.10 o successivo e git.

**Windows (PowerShell)**

```powershell
git clone https://github.com/ViciusLio/Magister
cd Magister
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[server]" -e packs/data -e packs/spec -e packs/pm
$env:MAGISTER_DEMO_DATA = "$PWD\demo-data"
.venv\Scripts\python deploy\magister_demo.py config
.venv\Scripts\python deploy\magister_demo.py tokens
.venv\Scripts\magister serve --demo --demo-tokens demo-data\identities\tokens.json --config demo-data\config\server.yaml --db demo-data\magister.db
```

**Linux e macOS**

```bash
git clone https://github.com/ViciusLio/Magister && cd Magister
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[server]" -e packs/data -e packs/spec -e packs/pm
export MAGISTER_DEMO_DATA="$PWD/demo-data"
python deploy/magister_demo.py config
python deploy/magister_demo.py tokens
magister serve --demo --demo-tokens demo-data/identities/tokens.json --config demo-data/config/server.yaml --db demo-data/magister.db
```

`config` scrive la configurazione del server per quattro persone della demo (anna, architetta;
vera e hugo, validatori; marco, gestore), e `tokens` stampa i loro token di accesso. L'ultimo
comando avvia la Control Room solo sul tuo computer, in modalità demo: è sempre visibile una
fascia rossa *DEMO, not for real use*.

Poi:

1. Apri <http://127.0.0.1:8000/visual#/guide> e incolla il token di anna.
2. Scegli lo scenario **Da solo alla tastiera**.
3. Avvia un'esecuzione di una linea dalla pagina Esecuzioni della Control Room. A ogni gate
   premi **Fai decidere vera (persona simulata)**: non puoi approvare la tua esecuzione, quindi
   decide una seconda persona simulata, e la catena di audit registra che era simulata.
4. Segui la guida. Gli altri scenari mostrano un rifiuto con rilavorazione, la separazione dei
   compiti, un validatore distratto fermato da un controllo deterministico, l'Andon e un
   registro di audit manomesso.

Il copione completo per presentarla ad altri: [copione della demo](docs/demo.it.md).

### Oppure solo da riga di comando (5 minuti)

```powershell
.venv\Scripts\magister demo data --persona rubberstamp --out demo-run
.venv\Scripts\magister audit verify --db demo-run/audit.db
```

(Su Linux e macOS: `magister demo data --persona rubberstamp --out demo-run`, poi
`magister audit verify --db demo-run/audit.db`.) Un validatore distratto (`rubberstamp`)
approva tutti i gate senza leggere. I dati contengono un errore piazzato apposta, quindi un
controllo deterministico (`reconcile`) trova le differenze e l'ultimo passaggio si rifiuta di
pubblicare. La run finisce `failed`, l'esito atteso per questa persona, quindi il comando esce
con 0. `audit verify` controlla la catena di hash della run. Apri `demo-run/report.html` per la
storia completa.

Prossimi passi:

- Prova gli altri validatori: `magister demo data --persona careful`, `hasty`, `absent`, oppure
  `--chaos` per un picco di costo che ferma la linea, e le altre demo (`magister demo spec`,
  `magister demo pm`). Vedi [Getting started](docs/getting-started.md) (in inglese).
- Costruisci una tua linea, solo YAML, senza Python:
  [La tua prima linea in 10 minuti](docs/first-line.it.md).
- Usa un modello reale con la tua chiave API: [Modelli reali](docs/models.md) (in inglese) e
  [modelli per stazione](docs/models.it.md).

## Come funziona, in un'immagine

```
ingest ─ profile ─ [ GATE ] ─ regole ─ [ GATE ] ─ transform ─ reconcile ─ … ─ [ GATE ] ─ pubblica
 tool     agente    umano     agente    umano      tool        tool                umano    tool
```

- **I gate sono strutturali.** Nessun output AI non approvato da un gate può raggiungere un
  passaggio che scrive o invia. Il motore rifiuta una linea del genere già quando la carica.
- **Separazione dei compiti.** Chi avvia una run non può approvarla, e nessuno approva la
  propria modifica.
- **Andon.** Una persona può fermare una run o tutte, in qualsiasi momento. Il motore ferma una
  run anche da solo, prima che una chiamata al modello possa superare il budget.
- **Registro a prova di manomissione.** Una catena di hash di ogni passaggio, verificabile con
  `magister audit verify`.
- **Osservabile.** Tracce e metriche OpenTelemetry.
- **Orientato all'AI Act.** Le funzioni corrispondono a obblighi di supervisione umana,
  registrazione e trasparenza. È una mappatura, non una certificazione, e non ha ancora avuto
  una revisione legale ([AI Act](docs/ai-act.md), in inglese).

Le parole in grassetto sono spiegate nel [Glossario](docs/glossary.it.md).

## Casi d'uso oggi

Il motore non conosce alcun dominio. Ogni caso d'uso è un **pack** con la sua linea.

| Caso d'uso | Pack | Stato | Nella demo | Con un modello reale |
|---|---|---|---|---|
| Consolidamento vendite giornaliero (dati) | `packs/data` | su `main` | modello e persone simulati | su richiesta, con la tua chiave (`--live`) |
| Dalla richiesta di modifica alla specifica approvata | `packs/spec` | su `main` | modello e persone simulati | su richiesta, con la tua chiave (`--live`) |
| Stato settimanale di progetto e registro RAID | `packs/pm` | su `main` | modello e persone simulati | su richiesta, con la tua chiave (`--live`) |
| Dalla richiesta di modifica alla pull request (SDLC) | `packs/sdlc` | su `main`; solo Linux e macOS | modello e persone simulati | opzione per Linux: i check girano come utente separato senza rete ([ADR 0014](docs/adr/0014-sdlc-check-isolation-separate-user.md)) |
| Costo per output consegnato (FinOps) | core: `magister costs` | su `main` | legge il registro | non applicabile |
| Sviluppo guidato dalle specifiche, governato (SDD) | `packs/sdd` | su `main`; solo Linux e macOS | modello e persone simulati | rifiutato oggi |
| Selezione del personale, solo proposte (HR) | `packs/hr` | su `main`; solo demo, candidati sintetici | modello e persone simulati | su richiesta, con la tua chiave (`--live`); non per candidati veri |
| Dalla richiesta al preventivo alla bozza di contratto | commerciale | pianificato, non iniziato | | |

"Su richiesta, con la tua chiave" vuol dire che il codice esiste e i suoi test girano contro un
finto server locale; in questo progetto nessuno ha ancora fatto girare queste linee contro un
provider vero. In tutte le demo le persone ai gate sono personaggi scriptati; nella
[Control Room](docs/control-room.md) sono persone vere. Dettagli per caso d'uso:
[Casi d'uso](docs/use-cases.it.md).

## Documentazione

Parti dall'[indice della documentazione](docs/README.md) (in inglese): è organizzato per tipo
di lettore (chi arriva per la prima volta, chi presenta la demo, chi scrive un pack, chi lo
gestisce, chi ne verifica sicurezza e conformità). Sono in italiano anche il
[glossario](docs/glossary.it.md), i [casi d'uso](docs/use-cases.it.md), il
[copione della demo](docs/demo.it.md), [FinOps](docs/finops.it.md) e il
[confronto con Orca](docs/comparisons/orca.it.md).

| | |
|---|---|
| [Glossario](docs/glossary.it.md) · [Concepts](docs/concepts.md) | le parole di Magister, in parole semplici |
| [Getting started](docs/getting-started.md) | installazione, tutte le demo, tutti i comandi |
| [Guarantees](docs/guarantees.md) | cosa impone il motore e cosa no |
| [Roadmap](docs/ROADMAP.md) · [Changelog](CHANGELOG.md) | a che punto è e dove va |

## Sviluppo

```bash
pip install -e ".[server]" -e packs/data -e packs/spec -e packs/pm -e packs/sdlc
pip install pytest pytest-cov ruff mypy opentelemetry-sdk types-PyYAML httpx
ruff check . && ruff format --check . && mypy && pytest
```

Su Windows i test che richiedono POSIX (i controlli dell'SDLC, il recupero del registro di
spesa dopo un crash) vengono saltati con un motivo, e `mypy --platform linux` controlla il
codice come fa la CI (lì `mypy` da solo segnala chiamate solo POSIX come `fcntl.flock`); vedi
[Getting started](docs/getting-started.md#supported-platforms). Regole per chi contribuisce,
persona o modello AI: [AGENTS.md](AGENTS.md), [CONTRIBUTING.md](CONTRIBUTING.md),
[SECURITY.md](SECURITY.md).

## Licenza

Apache-2.0. Vedi [LICENSE](LICENSE). Il core e i pack di riferimento sono open source; gli
eventuali moduli enterprise sono distribuiti a parte.
