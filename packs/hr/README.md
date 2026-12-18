# magister-hr: the "Hiring round" reference line

> **A reference implementation, NOT a compliant product.** AI used to recruit or select people
> is **high-risk** under the EU AI Act (Annex III, point 4(a)). This pack shows how a line can
> make the human decision structural; it does not make anyone's use of it lawful. **Every legal
> statement below needs review by qualified counsel before any real use**, and real use needs
> far more than this pack (see [What a real deployment would still need](#what-a-real-deployment-would-still-need)).
> It is meant for synthetic, pseudonymised candidates only. The pool must *declare*
> `synthetic: true`: that is a declaration by whoever wrote the file, not a detection. The line
> cannot tell synthetic from real data; it only refuses pools without the flag and profiles
> that carry contact details or protected-trait words (see point 6 below).
>
> **Status (Architect decision, 2026-12-17): ships in 0.1.0b1 as a demo only.** The live variant
> `hiring_round_live` is hidden unless a Control Room configuration opts it in through
> `live_lines`. Not to be used on real candidates.

Propose-only: agents draft, quote and suggest; **people decide**. The line has no way to score,
rank or reject a candidate.

*Italiano: [più sotto](#italiano).*

## Try it

```powershell
pip install -e . -e packs/hr
magister demo hr                          # careful people, English data
magister demo hr --lang it                # the same story on Italian data
magister demo hr --persona rubberstamp    # someone who approves everything (exits 1)
```

With a real model and your own key (real, billed calls; see [docs/models.md](../../docs/models.md)):

```powershell
magister demo hr --live --provider anthropic
```

The people stay simulated. The run budget defaults to the line's `budget_usd`, 0.75 USD: the
worst case of one real run (14 calls x 0.05 USD at most; the formula is in the line YAML and
[docs/models.md](../../docs/models.md), checked by `tests/test_hr_line_budget.py`). A typical run
costs far less; `--budget-usd` sets a lower cap, and the budget Andon stops the run there. A real model need not repeat the planted mistakes below, but the checks are the same.

## The line

```mermaid
flowchart LR
  A[job_brief<br/>tool] --> B[job_description<br/>agent] --> G1{{gate_criteria<br/>person}}
  G1 --> C[criteria_lock<br/>tool]
  C --> D[candidates<br/>tool] --> E[evidence<br/>agent, advisory] --> F[fairness_check<br/>tool]
  F --> H[shortlist_form<br/>tool: empty form] --> G2{{gate_shortlist<br/>person edits,<br/>2nd person approves}}
  G2 --> I[shortlist<br/>tool] --> J[interview_kit<br/>agent] --> G3{{gate_kit<br/>person}} --> K[publish<br/>tool, write: outbox]
```

| Station | Kind | What it does |
|---|---|---|
| `job_brief` | tool | Reads the role request; refuses it if it mentions a protected trait or a known proxy. |
| `job_description` | agent | Drafts the job description and a list of criteria, each with *why it is necessary*; flags criteria that may discriminate. |
| `gate_criteria` | gate | A person approves, rejects with a note (the agent revises) or edits the criteria. |
| `criteria_lock` | tool | Re-validates what was approved, refuses protected-trait terms and criteria still flagged, and freezes the criteria and their hash. From here on only these ids are accepted. |
| `candidates` | tool | Loads the **synthetic** pool. Profiles have no name, photo, age, gender, nationality or contact field: a profile with one is refused. |
| `evidence` | agent | For each candidate and approved criterion: verbatim quotes from the profile, or "not found". Nothing else fits the schema. Advisory: it feeds no step that acts. |
| `fairness_check` | tool | Stops the line if the evidence cites a criterion not approved, quotes text not in the profile, mentions a protected trait, or misses a candidate. |
| `shortlist_form` | tool | An empty decision form listing every candidate. |
| `gate_shortlist` | gate | A person **edits** the form: the decision, every candidate in or out, each with reasons citing approved criteria. **A second person approves** (the engine refuses an approval by the editor). |
| `shortlist` | tool | Refuses an unchanged form ("approving it decides nothing"), a decision that misses someone, reasons citing other criteria or mentioning protected traits. |
| `interview_kit` | agent | The same structured questions for every shortlisted candidate, one to three per approved criterion, with what a strong answer shows. |
| `gate_kit` | gate | A person approves, rejects with a note or edits the questions. |
| `publish` | tool (write) | Re-checks everything and writes the decision record and the kit to a local outbox (stand-in for an applicant tracking system). Never overwrites. |

### The planted story (simulated model)

| | careful | rubberstamp |
|---|---|---|
| Draft criteria include C5, "a degree from a top-ranked university" | HR reviewer rejects: not needed for the job, a proxy for social background. The agent drops it. | Approved. No check can tell that a criterion is not needed for the job. |
| The model adds a ranking and a "reject" list to the evidence | Refused by the schema; the model is asked again (a `json_repair` call in the audit) and answers with quotes only. | Same. |
| Shortlist | The hiring manager writes it, with reasons; the HR reviewer checks and approves. | Approves the empty form. `shortlist` refuses: **nobody is shortlisted, ranked or rejected; nothing is published**. |
| Interview question Q2 asks about origin and mother tongue | The hiring manager rejects it; the agent drops it. `publish` would refuse it anyway. | (not reached) |
| Outcome | Decision record and interview kit in the outbox. | Run failed, exit code 1. |

## What is enforced, and by what

Enforced by code (tests in `tests/`), whoever approves:

1. **No scores, no ranking, no automatic rejection.** The evidence schema has no field for a
   score, rank, rating, recommendation or free text (`extra="forbid"`); the kit schema has no
   per-candidate field. Candidates are always in pseudonymous id order, never the model's. No
   count of "found" items per candidate is computed anywhere, because it would be a score.
2. **Only a person decides.** The shortlist exists only if a person edits the form; approving it
   unchanged decides nothing. The engine requires a second person to approve the edit
   (four eyes). Every decision is recorded with who, when, what they saw (`seen_sha256`) and
   what the next write step reads (`seen_context_sha256`, ADR 0009), in a hash-chained audit.
3. **Only approved criteria are used downstream.** `criteria_lock` freezes them with a hash;
   `fairness_check`, `shortlist`, `interview_kit` and `publish` each refuse any other criterion
   id, and the kit must cover each approved criterion.
4. **Evidence is quoted, not invented.** Every quote must be found verbatim in that candidate's
   profile.
5. **No protected-trait words** in the role request, criteria, profiles, quotes, decision
   reasons or interview questions ([`lexicon.py`](src/magister_hr/lexicon.py), English and
   Italian). Criteria still flagged by the agent are refused until a person edits them.
6. **Synthetic data only, by declaration.** The pool must say `synthetic: true`, which is a
   self-declaration, not a detection. As a cheap heuristic, profiles that contain an e-mail
   address, a phone number or a web link are refused (real CVs usually do); so are identity
   fields and protected-trait words. Real data without those would still pass: keeping real
   data out is the operator's responsibility.
7. **Everything the engine already guarantees** (ADR 0002-0010): gates cannot be skipped,
   AI output never reaches a write step without a gate, budget and Andon, tamper-evident audit.

**Not** enforced, and why it matters:

- **Whether a criterion is needed for the job.** The rubberstamp run shows it: C5 goes through.
  Only competent, unhurried people catch it (AI Act Art. 14(4)).
- **Indirect proxies.** The lexicon finds explicit words ("native speaker", "bella presenza"),
  not a postcode, a club, a career gap or a school's reputation. It is a backstop, not a bias
  test, and it can flag harmless text.
- **Bias in the evidence the model chooses to quote or miss.** The check proves quotes are real,
  not that the model looked equally hard at everyone. That needs testing on real data.
- **The quality of the human decision.** The line records reasons; it cannot make them good.
- **The profiles themselves.** In real use, CVs carry names, photos, dates and gaps; this pack
  has no redaction step and refuses such data instead.

## AI Act and GDPR mapping

> **Needs legal review.** How we read the texts, to show what the line contributes. Not legal
> advice. Article numbers refer to Regulation (EU) 2024/1689 (the AI Act). **Dates of
> application are to be confirmed by legal review.** EUR-Lex lists Regulation (EU) 2026/1744
> ("Digital Omnibus on AI", 8 July 2026) amending the AI Act, and
> [docs/ai-act.md](../../docs/ai-act.md) and secondary sources say it moves the Annex III
> obligations to 2 December 2027; we could not read its operative text to confirm that date.

| Provision | What it asks (our reading) | What this pack contributes | What stays with you |
|---|---|---|---|
| AI Act Art. 6(2), Annex III point 4(a) | Systems for recruitment or selection (placing targeted ads, analysing and filtering applications, evaluating candidates) are high-risk. | Treat this line as high-risk. Do not rely on the Art. 6(3) derogation: extracting evidence about people from their profiles is close to profiling, which Art. 6(3) excludes. | The classification of your system. |
| AI Act Art. 9 | Risk management system. | Declared line, gates, budgets, deterministic checks, frozen at run time. | The risk assessment itself. |
| AI Act Art. 10 | Data governance, examination of possible biases. | Synthetic data only; pseudonymised profiles without protected fields. | Bias examination on real, representative data. |
| AI Act Art. 12 | Automatic record-keeping. | Hash-chained audit of every model call, artifact and decision, verifiable with `magister audit verify`. | Retention, protection, anchoring of the logs. |
| AI Act Art. 13 | Transparency and instructions for use to deployers. | This README: purpose, what is enforced, known limits. | Real instructions for use (provider obligation). |
| AI Act Art. 14 | Human oversight: understand limits, be aware of automation bias (14(4)(b)), decide not to use or override the output (14(4)(d)), stop (14(4)(e)). | Gates the AI cannot skip; the empty-form shortlist; four eyes; Andon; the rubberstamp demo shows where oversight is a person's job. | Competent, trained, unhurried people with authority to say no. |
| AI Act Art. 26 | Deployer duties: use per instructions, human oversight by competent people, keep logs, inform workers' representatives and workers before use at the workplace (26(7)), inform people subject to decisions (26(11)). | Records who decided what. | All of these, as the deployer. |
| AI Act Art. 27 | Fundamental rights impact assessment for some deployers. | none | Check whether it applies to you. |
| AI Act Art. 86 | Right to an explanation of decisions based on high-risk system output. | The decision record keeps the reasons per candidate and per criterion. | Answering the person. |
| AI Act Art. 5(1)(f) | Prohibits emotion recognition in the workplace (with narrow exceptions). | The kit is text questions; the pack analyses no voice, face or video. | Never add such tools to interviews. |
| GDPR Art. 22 | No decision based solely on automated processing with significant effects. | The line cannot decide: a person writes the decision, a second person approves it. | That the human involvement is meaningful (authority, competence, time). |
| GDPR Art. 5(1)(c), 25 | Data minimisation, data protection by design. | Pseudonymised profiles; no identity or protected fields; refusal of protected terms. | Pseudonymisation and redaction of real CVs. |
| GDPR Art. 9 | Special categories of data. | The lexicon refuses explicit mentions in all texts. | Lawful basis and safeguards if any such data exists. |
| GDPR Art. 13-14 | Inform candidates. | none | Notices to candidates, including about AI use. |
| GDPR Art. 35 | Data protection impact assessment for likely high risk. | The documentation and audit help. | The DPIA itself (likely needed). |
| Italy: D.Lgs. 276/2003 Art. 10; D.Lgs. 198/2006 Art. 27; L. 300/1970 Art. 8 | Ban on pre-selection and inquiries on protected grounds (age, sex, marital status, origin, beliefs, union membership, disability...). | Lexicon in English and Italian, refusals at every step. | Everything a lexicon cannot see. |
| Italy: D.Lgs. 152/1997 Art. 1-bis (from D.Lgs. 104/2022); L. 132/2025 Art. 11 | Inform about automated systems relevant to hiring; AI at work. | none | The information duties. |
| Directive (EU) 2023/970 Art. 5 | Pay transparency for applicants; no questions on pay history. | none: the job description has no pay range. | Pay information in the job ad. |

## What a real deployment would still need

- A **legal review** of all of the above, and of your role (provider, deployer or both).
- A **DPIA** (GDPR Art. 35) and, where it applies, a fundamental rights impact assessment
  (AI Act Art. 27).
- **Bias testing on real data**: the evidence the model quotes or misses, by group, measured with
  a method that does not need protected attributes in the line itself.
- **Redaction and pseudonymisation** of real CVs before the line sees them, and a review of what
  the model provider receives (prompts go to an external service in live mode).
- **Notices to candidates** and to workers' representatives; a way to contest a decision and
  get an explanation.
- **Training** for the people at the gates, enough time per decision, and monitoring of
  approval patterns (a rubberstamp is visible in the audit).
- **Retention and erasure of candidate data.** This pack handles synthetic data only and has no
  retention or erasure mechanism: the audit chain is append-only and hash-chained, so it must not
  hold personal data that may have to be erased (GDPR Art. 5(1)(e), 17). A production deployment
  needs a retention schedule for profiles, decision records, kits and logs, a way to erase or
  anonymise a candidate's data when it ends, and a design that keeps personal data out of the
  chain (references and hashes only), balanced against the logging duties of AI Act Art. 12
  and 26(6).
- An applicant tracking system integration that keeps the "propose-only" property.

### Published formats

`publish` writes `<round>.decision.json`, whose `"format"` is `magister-hr/decision-record/v1`,
and `<round>.interview-kit.md`, which starts with `<!-- format: magister-hr/interview-kit/v1 -->`.
A record may be read years later (for example to explain a decision, AI Act Art. 86), so any
incompatible change gets a new version.

## In the Control Room

`hiring_round` (simulated model) is hosted like any installed line. `hiring_round_live` is
hosted only when the server configuration opts it in (ADR 0010):

```yaml
live_lines:
  hiring_round_live: {provider: anthropic}   # budget: the line's worst case, 0.75
```

At `gate_shortlist`, edit the form JSON: set `"status": "decided"` and fill `shortlisted` and
`not_shortlisted` with `{"candidate_id": ..., "reasons": [{"criterion_id": ..., "note": ...}]}`.
Another validator then approves your edit.

---

## Italiano

> **Implementazione di riferimento, NON un prodotto conforme.** L'IA usata per assumere o
> selezionare persone è **ad alto rischio** per l'AI Act (allegato III, punto 4(a)). Il pack
> mostra come rendere strutturale la decisione umana; non rende lecito l'uso di nessuno.
> **Ogni affermazione giuridica va verificata da un legale prima di qualsiasi uso reale.**
> È pensato solo per candidati sintetici e pseudonimizzati: il file deve *dichiarare*
> `synthetic: true`, una dichiarazione e non un rilevamento. La linea rifiuta i pool senza il
> flag e i profili con contatti (e-mail, telefono, link) o parole legate a tratti protetti, ma
> non sa distinguere dati reali da dati sintetici.
>
> **Stato (decisione dell'Architect, 17/12/2026): in 0.1.0b1 solo come demo.** La variante live
> `hiring_round_live` resta nascosta salvo opt-in esplicito in `live_lines`. Da non usare su
> candidati reali. Le date di applicazione dell'AI Act citate sono da confermare con un legale.

Gli agenti propongono, **le persone decidono**. La linea non ha modo di dare punteggi, stilare
classifiche o scartare candidati.

**Provarlo**: `magister demo hr --lang it` (persona attenta), `magister demo hr --lang it
--persona rubberstamp` (chi approva tutto senza leggere: esce con 1, nessuno in shortlist,
niente pubblicato), `--live --provider NOME` con la propria chiave (budget: il caso peggiore della linea, 0,75
USD, salvo `--budget-usd`).

**La linea**: richiesta del ruolo → bozza dell'annuncio e dei criteri (agente, ciascuno con il
perché è necessario) → `gate_criteria` (persona) → `criteria_lock` (da qui solo i criteri
approvati) → candidati sintetici → evidenze (agente: citazioni testuali dal profilo o "non
trovato", nessun punteggio) → `fairness_check` (controllo deterministico) → modulo di shortlist
vuoto → `gate_shortlist` (una persona scrive la decisione con i motivi, una seconda la approva)
→ kit di colloquio strutturato (agente) → `gate_kit` (persona) → pubblicazione nella outbox.

**Garantito dal codice**: niente punteggi, classifiche o scarti automatici (gli schemi non hanno
campi per farlo); la shortlist esiste solo se una persona la scrive e una seconda la approva;
solo i criteri approvati possono essere usati a valle; ogni citazione deve trovarsi alla
lettera nel profilo; nessun termine legato a tratti protetti (età, sesso, stato civile,
origine, religione, disabilità, orientamento, opinioni, aspetto: es. "madrelingua", "bella
presenza", "neolaureato") in criteri, profili, citazioni, motivi e domande.

**Non garantito**: che un criterio serva davvero al lavoro (la persona "rubberstamp" lascia
passare C5, "laurea in un ateneo di prestigio"); i proxy indiretti; la distorsione in ciò che il
modello sceglie di citare; la qualità della decisione umana.

**Riferimenti normativi** (da verificare con un legale): AI Act artt. 6(2) e allegato III 4(a),
9, 10, 12, 13, 14, 26, 27, 86, 5(1)(f); GDPR artt. 5, 9, 13-14, 22, 25, 35; D.Lgs. 276/2003
art. 10; D.Lgs. 198/2006 art. 27; Statuto dei lavoratori art. 8; D.Lgs. 152/1997 art. 1-bis
(introdotto dal D.Lgs. 104/2022); L. 132/2025 art. 11; direttiva (UE) 2023/970 art. 5. La
tabella sopra dice cosa offre il pack e cosa resta a chi lo usa.

**Per un uso reale servirebbero ancora**: revisione legale, DPIA, test di distorsione su dati
reali, pseudonimizzazione dei CV, informative ai candidati e alle rappresentanze, formazione e
tempo per chi decide, possibilità di contestare e ottenere una spiegazione; **conservazione e
cancellazione dei dati dei candidati** (il pack usa solo dati sintetici e non ha né l'una né
l'altra: la catena di audit è append-only e non deve contenere dati personali da cancellare).

**Formati pubblicati**: `decision.json` ha `"format": "magister-hr/decision-record/v1"`, il kit
inizia con `<!-- format: magister-hr/interview-kit/v1 -->`; ogni modifica incompatibile cambia
la versione.
