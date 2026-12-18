# Magister PM pack

Reference line **`weekly_project_status`** (v1): a project manager's weekly status report,
written by agents from a Jira-like export, under human control. Design and limits:
[ADR 0018](../../docs/adr/0018-pm-pack-weekly-status.md) (Proposed). Italiano: [see below](#italiano).

```
tickets ─ metrics ─ status_draft ─ raid ─ [gate_report] ─ grounding_check ─ stakeholder_report ─ [gate_send] ─ publish
 (tool)   (tool)     (agent)      (agent)    (human)         (tool)             (agent)            (human)     (tool, write)
                                                │
              rejection with a note ────────────┘ back to status_draft (raid runs again)
```

| Station | What it does |
|---|---|
| `tickets` | Loads `issues.json` or `issues.csv` and `project.json` (and last week's report if present) from the inbox. Refuses anything inconsistent. |
| `metrics` | Deterministic: throughput, overdue, blocked, scope change vs last week, burn-up, velocity, forecast finish, a suggested traffic light. No model. |
| `status_draft` | Agent: traffic light, headline and claims. Every claim cites ticket keys and declares every number it quotes. |
| `raid` | Agent: risks, assumptions, issues, dependencies, each with probability, impact, owner role, proposed mitigation and evidence (ticket keys). |
| `gate_report` | The project manager approves, edits, or rejects with a note (the note goes back to `status_draft`). The gate shows a **preview** of the grounding check. |
| `grounding_check` | Deterministic tool. Recomputes the check from the export and **stops the line** if anything is not grounded, whatever the gate decided. |
| `stakeholder_report` | Agent: short executive version of the approved draft. |
| `gate_send` | The project manager approves what will be sent. |
| `publish` | Tool (write): Markdown, HTML and JSON into `outbox/` (a stand-in for e-mail or Confluence). Re-runs the grounding check on everything it writes; never overwrites a file. |

Why `grounding_check` sits after `gate_report` and not before it: the engine forbids a station
from reading an artifact that a later gate has yet to approve. So the agents attach the same
check to their own output as an advisory *preview* (a separate artifact the person sees at the
gate), and the authoritative run happens right after the approval and again inside `publish`.

## Try it (offline, no keys)

```bash
pip install -e . -e packs/pm
magister demo pm                        # careful: rejects the ungrounded first draft, the revision ships
magister demo pm --persona rubberstamp  # approves everything: grounding_check still stops the line
magister demo pm --persona absent       # nobody decides: the run waits, gates never auto-approve
magister demo pm --format csv           # the same story from a Jira-style CSV export
```

The synthetic project ("Customer Portal Migration") has 32 tickets over an 8-week plan, reported
at the end of week 6: scope grew by 3 tickets in the last week, 2 tickets are blocked (one by a
still-open ticket), 3 are overdue, and the forecast finish is 1.5 weeks after the milestone, so
the metrics say **red**. The scripted model's **first** answers contain the mistakes a real model
makes: a status of *green*, a wrong overdue count, a ticket that does not exist, a number
with no source, RAID items with no evidence. `careful` reads the preview, rejects with a note and
the second answers are grounded. `rubberstamp` approves the first draft unread: `grounding_check`
fails the run (exit code 0 means "as expected for this persona") and `outbox/` stays empty.
Every run writes `audit.db`: `magister audit verify --db <folder>/audit.db`.

## Live, with a real model

```bash
pip install -e ".[live]" -e packs/pm
magister models --models magister.models.example.yaml list      # see docs/models.md
magister demo pm --live --provider anthropic
```

You bring your own key (an environment variable named in the models file; it never reaches the
audit chain or the output). The run budget defaults to **the line's worst case** with your
model, printed at start (`worst case for this line: $X`): 3 agents x up to 3 runs (gate
retries) x 2 asks (the grounding re-ask) x 2 (one JSON repair) = 36 calls, times the most one
call can be charged ($1.80 for a provider without prices, charged $0.05 per call; with prices
the per-call bound assumes prompts up to 200,000 characters, and the engine still stops a run
before any call that would exceed the budget). A run stopped by the Andon exits 3. With an
unpriced config, set the provider's cap (`budget_usd` in the models file) to at least $1.80,
or add prices: a lower cap stops the run (exit 3) by design. The
provider's own cap also applies, and the simulated manager never grants extra budget on a live run. Agents send the JSON
Schema of the answer, may ask the model to repair invalid JSON once, and, if the preview found
ungrounded statements, re-ask once with the findings. The people are still personas
(`people_simulated: true`); a real model need not repeat the planted mistakes. A live run costs
about 5 calls (more after a rejection). The Control Room can host the live variant
(`pm_weekly_status_live`) when its configuration lists it in `live_lines` (ADR 0010).

## Plug in a real Jira export

Put these files in one folder (all names fixed) and run
`magister demo pm --live --provider NAME --inbox that/folder`. The files are validated and copied;
your folder is not modified. `--inbox` needs `--live`: the offline script is written for the demo
project only.

`project.json`
```json
{"name": "My project", "start": "2026-10-19", "weeks_total": 8,
 "milestone": "Beta release", "milestone_date": "2026-12-11", "as_of": "2026-11-27"}
```

`issues.json` (`{"issues": [...]}` or a list) with, per issue: `key`, `summary`, `status`,
`assignee_role`, `created`, `resolved` (only when done), `due`, `points`, `links`
(`[{"type": "blocks | is blocked by | relates to", "key": "PROJ-2"}]`).
Or `issues.csv` with the columns `Issue key, Summary, Status, Assignee role, Created, Resolved,
Due date, Story points, Linked issues` (`is blocked by:PROJ-2;relates to:PROJ-9`). Dates: ISO or
Jira's `18/Nov/26 9:14 AM`. Optional `previous_report.json`: last week's published `.json`.

Things to know before you rely on it:
- **Roles, not people.** The export must carry a role (add a Jira field or map teams to roles);
  there is no column for a person's name, on purpose.
- **Statuses are mapped explicitly** (`loader.STATUS_CATEGORY`); an unknown status stops the run
  instead of being guessed. Add yours there.
- A ticket whose status is Done must have a resolution date, and the reverse; keys must look like
  `PROJ-123`; links must point at tickets in the export.
- Real Jira CSV exports have repeated columns and locale-specific headers; rename them to the
  names above first. The loader is not a Jira API client and has no credentials.

## What is guaranteed

By deterministic code, in tests (`tests/`), independent of the model and of the people:
- every ticket key in a text, and every key a claim or RAID item cites, exists in the export;
- every number in a claim's or RAID item's text is declared as a figure of that same statement,
  and every declared figure (metric name, value) equals the metrics: an invented or mistyped
  number fails, a number copied from the wrong metric fails;
- a claim of kind overdue, blocked, completed, scope added or scope removed cites only tickets
  that are in the matching list of the metrics;
- dates in a text are dates of the export; owner roles are roles of the export;
- no RAID item without existing evidence; the RAID log is not empty;
- the traffic light is never greener than the rules on the metrics allow, and the executive
  report keeps the status of the approved draft;
- `grounding_check` and `publish` fail the run when any of this is broken, **even if every gate
  was approved** (`rubberstamp` test); `publish` checks the executive report, which only
  `gate_send` reviews, and it never overwrites a published file;
- everything written to `outbox/` is escaped (HTML is one file, no script, no external resource,
  a strict CSP; Markdown specials are escaped);
- the engine's own guarantees: gates are structural, decisions are bound to what the person saw
  (`seen_sha256`, plus the context the write step reads), the chain is hash-linked and verifiable.

## What is not guaranteed

- **Relevance.** A real, correctly listed ticket may not support the sentence that cites it (the
  kind check narrows this for five kinds, not for `progress`, `forecast` or `other`). That is
  what the project manager reads for. The test suite documents it (`known_limit` tests).
- **Numbers in words** ("eleven") are not detected; the prompt forbids them and the person reads.
- **Causes, names, tone and advice** in free text are not checked: "the vendor is late" has no
  figure and no key to fail on, and a ticket summary may carry text that tries to steer the model
  (it is passed as data and checked only by the above).
- **The metrics are only as good as the export:** wrong dates, a missing resolution date, a
  status mapped to the wrong category give wrong but consistent numbers, and the check will call
  them grounded. `as_of` is whatever `project.json` says.
- **Forecast is a simple rule** (remaining points over the last three weeks' average velocity),
  not a schedule. The traffic-light thresholds are the pack's, not your organisation's.
- **Simulated people are not people.** The personas show the line working; they do not show how
  fast a real reviewer is, or what they miss.
- The outbox is a folder. Nothing is sent to e-mail or Confluence; a real adapter would need its
  own credentials, escaping and a second look at ADR 0009 (gates bind what side effects act on).
- Not assessed under the EU AI Act (a status report is not obviously high risk; whether a
  tool that ranks or judges people's work would be, is for legal review: it does not do that).
- An edit at a gate is not re-previewed; the authoritative check still recomputes it.

## Tests

```bash
cd packs/pm && pytest && mypy && ruff check . && ruff format --check .
```
Workflow: [`.github/workflows/pm-pack.yml`](../../.github/workflows/pm-pack.yml) (separate from `ci.yml`).

---

## Italiano

Linea di riferimento **`weekly_project_status`**: il report di stato settimanale di un project
manager, scritto da agenti a partire da un export in stile Jira, sotto controllo umano. Stesso
diagramma di sopra; le stazioni sono quelle della tabella inglese.

**Prova offline (senza chiavi):** `pip install -e . -e packs/pm`, poi `magister demo pm`
(`--persona careful | rubberstamp | absent`). Il progetto sintetico ha 32 ticket, 8 settimane,
report a fine settimana 6, scope cresciuto di 3 ticket, 2 ticket bloccati, 3 in ritardo e una
previsione di fine 1,5 settimane dopo la milestone: le metriche dicono **rosso**. Le prime
risposte del modello simulato contengono gli errori tipici di un modello vero (stato verde, un
conteggio sbagliato, un ticket inesistente, un numero senza fonte, voci RAID senza evidenza).
`careful` legge l'anteprima del controllo, rifiuta con una nota e la seconda versione è
fondata. `rubberstamp` approva tutto senza leggere: `grounding_check` ferma comunque la linea e
`outbox/` resta vuota.

**Con un modello vero:** `magister demo pm --live --provider NOME`, con la tua chiave (variabile
d'ambiente indicata nel file dei modelli); il budget di default è il caso peggiore della linea,
stampato all'avvio. Un run fermato dall'Andon esce con 3. Senza prezzi nel file dei modelli
il tetto del provider (`budget_usd`) deve essere almeno 1,80 USD, oppure aggiungi i prezzi:
un tetto più basso ferma il run (uscita 3), per progetto.
Le persone restano simulate.

**Il tuo export Jira:** una cartella con `project.json`, `issues.json` oppure `issues.csv`
(colonne: `Issue key, Summary, Status, Assignee role, Created, Resolved, Due date, Story points,
Linked issues`) e, se c'è, `previous_report.json`; poi `magister demo pm --live --provider NOME
--inbox cartella`. Servono i **ruoli**, non i nomi delle persone; gli stati sono mappati
esplicitamente (`loader.STATUS_CATEGORY`) e uno stato sconosciuto ferma la linea.

**Cosa è garantito (codice deterministico, anche se tutti i gate sono approvati):** ogni chiave
di ticket citata esiste; ogni numero scritto è dichiarato come cifra della stessa frase ed è
uguale alle metriche; un'affermazione di tipo "in ritardo", "bloccato", "completato", "scope
aggiunto/rimosso" cita solo ticket delle liste corrispondenti; nessuna voce RAID senza evidenza;
lo stato non è mai più verde di quanto le metriche consentano; `publish` non sovrascrive mai un
file e scrive solo testo con escape.

**Cosa non è garantito:** che un ticket reale sostenga davvero la frase che lo cita; i numeri
scritti a parole; cause, nomi e tono nel testo libero; la qualità dell'export (date o stati
sbagliati danno numeri sbagliati ma coerenti); la previsione è una regola semplice; le persone
simulate non sono persone; l'outbox è una cartella, non una e-mail né Confluence; nessuna
valutazione AI Act. Ciò che resta fuori dal controllo lo legge il project manager al gate.
