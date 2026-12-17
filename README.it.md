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

> **Stato: beta (0.1.0b1). Non è pronto per la produzione.** I pacchetti non sono ancora su
> PyPI, quindi si installa da questo repository. I provider di modelli reali sono supportati,
> ma sono stati provati solo contro un finto server locale, non contro un provider vero. Tutte
> le demo qui sotto girano offline con un modello simulato e persone simulate. Cosa impone oggi
> il motore, e cosa no, è nella [pagina delle garanzie](docs/guarantees.md) (in inglese). La
> checklist per la produzione arriva con la [PR #26](https://github.com/ViciusLio/Magister/pull/26).

## Avvio rapido (5 minuti, offline, senza chiavi API)

Servono Python 3.10 o successivo e git.

**Windows (PowerShell)**

```powershell
git clone https://github.com/ViciusLio/Magister
cd Magister
python -m venv .venv
.venv\Scripts\python -m pip install -e . -e packs/data
.venv\Scripts\magister demo data --persona rubberstamp --out demo-run
.venv\Scripts\magister audit verify --db demo-run/audit.db
```

**Linux e macOS**

```bash
git clone https://github.com/ViciusLio/Magister && cd Magister
python3 -m venv .venv && . .venv/bin/activate
pip install -e . -e packs/data
magister demo data --persona rubberstamp --out demo-run
magister audit verify --db demo-run/audit.db
```

Che cosa hai visto: un validatore distratto (`rubberstamp`) ha approvato tutti i gate senza
leggere. I dati contenevano un errore piazzato apposta, quindi un controllo deterministico
(`reconcile`) ha trovato le differenze e l'ultimo passaggio si è rifiutato di pubblicare. La
run finisce `failed`, che è l'esito atteso per questa persona, quindi il comando esce con 0.
`audit verify` poi controlla la catena di hash della run. Apri `demo-run/report.html` in un
browser per la storia completa.

Prossimi passi:

- Prova gli altri validatori: `magister demo data --persona careful`, `hasty`, `absent`, oppure
  `--chaos` per un picco di costo che ferma la linea. Vedi [Getting started](docs/getting-started.md) (in inglese).
- Segui il [copione della demo](docs/demo.it.md) per presentare Magister ad altri, compresa la
  Control Room web con persone vere ai gate. Una demo guidata e visuale dentro la Control Room
  arriva con la [PR #28](https://github.com/ViciusLio/Magister/pull/28).
- Usa un modello reale con la tua chiave API: [Real models](docs/models.md) (in inglese).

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
| Dalla richiesta di modifica alla pull request (SDLC) | `packs/sdlc` | su `main`; solo Linux e macOS | modello e persone simulati | rifiutato oggi; un'opzione per Linux arriva con la [PR #19](https://github.com/ViciusLio/Magister/pull/19) |
| Costo per output AI accettato (FinOps) | core: `magister costs` | su `main` | legge il registro | non applicabile |
| Sviluppo guidato dalle specifiche, governato | `packs/sdd` | arriva con la [PR #21](https://github.com/ViciusLio/Magister/pull/21) | | |
| Selezione del personale, solo proposte | `packs/hr` | arriva con la [PR #25](https://github.com/ViciusLio/Magister/pull/25) | | |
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
