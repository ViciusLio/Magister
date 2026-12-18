# Per chi arriva da Kiro o da Claude Code

[English](coming-from-kiro-or-claude-code.md)

*Scritto il 18 dicembre 2026 a partire dalla documentazione pubblica dei due prodotti, come la si
leggeva quel giorno. I prodotti cambiano in fretta: prima di fidarti di un dettaglio, controlla
la loro documentazione. Dove questa pagina scrive "non trovato nella loro documentazione",
intende che l'autore non l'ha trovato, non che non esista. Questa pagina non è una
classifica.*

Kiro e Claude Code sono assistenti per scrivere codice. Aiutano uno sviluppatore a scrivere,
provare e modificare software, e lo fanno bene. Magister non è un assistente per il codice.
Esegue un processo fatto di passi AI e di decisioni umane, in qualsiasi dominio, e conserva il
registro di chi ha deciso che cosa.

Se usi già uno dei due, questa tabella collega ciò che conosci.

| Conosci | Kiro | Claude Code | Magister |
|---|---|---|---|
| Unità di lavoro | una spec e i suoi task | una sessione | una **linea** (stazioni in un file YAML) e le sue **run** |
| Approvazione umana | tra le fasi della spec; revisione del diff in modalità supervisionata | per azione, secondo la modalità di permesso; approvazione di un piano | un **gate**: una persona identificata approva, respinge o modifica artefatti precisi |
| Saltare l'approvazione | possibile (Quick Spec, Autopilot) | possibile (modalità di permesso, regole di consenso) | non per un passo che scrive o invia: la linea è rifiutata al caricamento |
| Chi può approvare | chi usa l'IDE | chi usa la sessione | controllato per ruolo; chi ha avviato una run non può approvarla |
| Controlli automatici | hook, che possono bloccare una chiamata a uno strumento | hook, che possono bloccare una chiamata a uno strumento | ispettori, stazioni strumento e il [valutatore](evaluator.it.md) (un controllo nel codice prima del gate) |
| Hook | attivati da eventi dell'editor e dell'agente | attivati da eventi dell'agente | [hook osservatori](hooks.it.md): un webhook firmato quando un gate aspetta; osservano soltanto e non possono bloccare |
| Agenti in parallelo | subagent | subagent, worktree | [gruppi paralleli](usecases/parallel-agents.it.md) e [un master con ondate di worker](usecases/factory-that-built-magister.it.md) |
| Istruzioni permanenti | file di steering | `CLAUDE.md` | la linea e i suoi prompt, con l'hash in ogni run |
| Arresto di emergenza | fermare l'agente | interrompere | la corda **Andon**: chiunque ferma, un manager rilascia, tutto registrato |
| Budget | limiti d'uso del piano | tetto di spesa per run, statistiche | un caso peggiore calcolato prima dell'avvio |
| Registro | chat e file di spec | trascrizione, telemetria | un registro di audit a catena di hash, verificabile con un comando |

Non trovato nella loro documentazione: una regola per cui chi avvia un lavoro non può
approvarlo, e un registro a prova di manomissione (firmato o a catena di hash). Questo non prova
che manchino.

**Dove sono chiaramente migliori.** Scrivere codice. Integrazione con l'editor. Strumenti e
connettori (Magister non ne ha ancora). Maturità, documentazione e comunità. Modelli reali usati
ogni giorno in produzione: Magister è una beta, gira di default su un modello simulato ed è
stato provato con un provider vero solo sulla demo dati e sulla linea di due diligence, su
Anthropic.

**Dove Magister è diverso.** L'approvazione è una regola del motore, non un'impostazione. Chi
approva è identificato e controllato. Il registro di audit rivela le manomissioni. Il budget è
un limite noto prima della run, e l'Andon ferma una run prima che una chiamata al modello possa
superarlo.

**Usarli insieme.** Una stazione di Magister può essere codice, quindi in teoria potrebbe
chiamare un altro strumento. Nessuna linea di Magister distribuita lo fa con un agente che
scrive codice: consideralo un'idea, non una funzione. Ciò che Magister aggiunge intorno a
qualsiasi stazione è il gate, il registro di audit e il budget.

Fonti (lette il 18 dicembre 2026): le stesse della pagina inglese.
