# Guida per chi valuta

*English: [Guide for evaluators](evaluate.md).*

Ti hanno chiesto di provare Magister e di dire se è utile. Questa pagina ti porta da zero a
un'opinione informata in circa 30 minuti, senza rete né chiavi API, e finisce con le domande a
cui ti chiediamo di rispondere.

## Che cos'è Magister, in cinque righe

1. Un framework Python che fa lavorare agenti AI come una **linea di produzione**: ogni passo è
   una stazione.
2. Ai **gate** la linea si ferma e una persona approva, rifiuta con una nota o modifica.
3. Chi avvia un'esecuzione non può approvarla (**separazione dei compiti**), e un manager può
   fermare una esecuzione o tutte le linee insieme (l'**Andon**).
4. Ogni passo, chiamata al modello e decisione finisce in una **catena di audit** che un solo
   comando verifica.
5. È una **beta** (0.1.0b1): basta per giudicare l'idea, non per lavoro vero.

Le parole che non conosci sono nel [glossario](glossary.it.md).

### Che cos'è un agente qui, e che cosa non è

In Magister un **agente** è una stazione della linea con un compito suo: un ruolo detto in una
frase, un contratto fisso su che cosa legge e che cosa deve consegnare (controllato con uno
schema), un modello scelto per stazione (un livello come `small`, o quello predefinito della
linea) e un tetto alla lunghezza della risposta; quello che spende conta sull'unico budget
dell'esecuzione. Lavora sotto i gate e ogni sua chiamata finisce
nella catena di audit. **Non** è un ciclo autonomo che sceglie da sé gli strumenti, esegue codice
o agisce nel mondo per conto suo: un agente scrive una bozza, il codice semplice controlla e
scrive, e le persone decidono. Dentro un'esecuzione le stazioni lavorano una dopo l'altra; più
esecuzioni possono lavorare nello stesso momento. Nel Control Room il **Reparto** (in ogni pagina
di esecuzione) e **Al lavoro adesso** (nella pagina Esecuzioni) mostrano proprio questo.

## Il modo più rapido per provarlo

Magister non è pubblicato su PyPI: lo installi da questo repository. Servono Python 3.10 o
successivo e git. Scegli una delle tre strade; tutte finiscono con la demo guidata.

**Windows (PowerShell)**

```powershell
git clone https://github.com/ViciusLio/Magister
cd Magister
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[server,documents]" -e packs/data -e packs/spec -e packs/pm -e packs/hr
$env:MAGISTER_DEMO_DATA = "$PWD\demo-data"
.venv\Scripts\python deploy\magister_demo.py config
.venv\Scripts\python deploy\magister_demo.py tokens
.venv\Scripts\magister serve --demo --demo-tokens demo-data\identities\tokens.json --config demo-data\config\server.yaml --db demo-data\magister.db
```

**Linux e macOS**

```bash
git clone https://github.com/ViciusLio/Magister && cd Magister
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[server,documents]" -e packs/data -e packs/spec -e packs/pm -e packs/hr -e packs/sdlc -e packs/sdd
export MAGISTER_DEMO_DATA="$PWD/demo-data"
python deploy/magister_demo.py config
python deploy/magister_demo.py tokens
magister serve --demo --demo-tokens demo-data/identities/tokens.json --config demo-data/config/server.yaml --db demo-data/magister.db
```

**GitHub Codespace.** Nella pagina del repository: **Code → Codespaces → Create codespace on
main**. Il container installa il nucleo con i pack data e SDLC (circa 3 minuti); nel suo
terminale aggiungi gli altri con `pip install -e packs/spec -e packs/pm -e packs/hr -e packs/sdd`,
poi esegui i comandi Linux da `export MAGISTER_DEMO_DATA=...` in giù. Il Control Room accetta
solo un indirizzo `localhost`, quindi apri il Codespace in **VS Code desktop** per raggiungere
la porta 8000; il Codespace nel solo browser non riesce a mostrarlo.

`config` scrive una configurazione del server per quattro persone della demo: **anna**
(architetto), **vera** e **hugo** (validatori) e **marco** (manager). `tokens` stampa i loro
token di accesso: tieni a portata di mano quell'output. Il server ascolta solo sulla tua
macchina e mostra sempre un banner rosso *DEMO, not for real use*.

Poi apri <http://127.0.0.1:8000/visual#/guide>, incolla il token di anna e scegli lo scenario
**Da solo alla tastiera: decide una seconda persona simulata**. Avvia un'esecuzione dalla pagina
**Esecuzioni** del Control Room; a ogni gate premi **Fai decidere vera (persona simulata)** e
scegli come decide: attenta, timbro, o respingi con una nota. Non puoi approvare la tua stessa
esecuzione, quindi decide una persona simulata, e la catena di audit registra che era simulata.
La guida ha un coach che spiega ogni passo in parole semplici.

Più dettagli, e un copione per mostrarlo ad altri: [runbook della demo](demo.it.md).

## Un percorso di 30 minuti in cinque scenari

Tutti e cinque sono nella guida (`/visual#/guide`), che spunta i passi mentre accadono. Per
quelli che richiedono una seconda persona vera, accedi di nuovo in una finestra privata del
browser con un altro token.

| # | Scenario nella guida | Cosa fai | Cosa guardare |
|---|---|---|---|
| 1 | **Percorso felice** | Avvia un'esecuzione come anna; approva ogni gate (come vera in una finestra privata, oppure con *Fai decidere vera*, attenta) | L'esecuzione arriva in fondo. Ogni gate mostra che cosa la persona sta approvando. La catena di audit dell'esecuzione si verifica (**Registro di audit**). |
| 2 | **Rifiuto e rilavorazione** | A un gate, rifiuta con una nota che dice cosa non va | L'agente lavora di nuovo con la tua nota; approvi il lavoro rivisto allo stesso gate. La nota resta nel registro. |
| 3 | **Separazione dei compiti** | Avvia un'esecuzione come anna, poi apri il suo gate come anna | I pulsanti sono spenti e la pagina dice perché. Decide una persona diversa (vera). Un tentativo dall'API viene rifiutato e registrato. |
| 4 | **Andon e stop di budget** | Accedi come marco (manager); tira l'Andon sull'esecuzione o su tutte; rilascialo con un motivo | La linea si ferma; nulla si muove fino al rilascio; il motivo viene registrato; poi l'esecuzione riprende. |
| 5 | **Audit manomesso rilevato** | Da riga di comando (sotto): esegui una demo, fai una copia manomessa del suo database, verifica entrambi | L'originale si verifica; la copia fallisce e l'output indica il record alterato. Il database del Control Room non viene mai toccato. |

Scenario 5, su Windows (in un secondo terminale, nella cartella del repository):

```powershell
.venv\Scripts\magister demo data --out demo\careful
.venv\Scripts\python deploy\magister_tamper_demo.py demo\careful\audit.db demo\tampered.db
.venv\Scripts\magister audit verify --db demo\careful\audit.db
.venv\Scripts\magister audit verify --db demo\tampered.db
```

Su Linux e macOS, gli stessi comandi con `/` al posto di `\` e senza `.venv\Scripts\`.

Se hai tempo, la guida ha altri due scenari: **Il validatore mette il timbro: il controllo lo
ferma lo stesso** (approva tutto sulla linea spec e guarda un controllo deterministico rifiutare
la pubblicazione) e quello da cui sei partito.

## Le demo da riga di comando, una per pack

Ognuna gira senza rete in pochi secondi, con modello e persone simulati, e stampa la storia
mentre accade: ogni stazione, gate e decisione. La demo data scrive anche un `report.html` nella
sua cartella di output. Su Windows metti davanti `.venv\Scripts\`.

| Pack | Comando | Cosa mostra |
|---|---|---|
| data | `magister demo data --persona rubberstamp` | Un validatore distratto approva tutto; il controllo di riconciliazione blocca comunque la pubblicazione. |
| spec | `magister demo spec --persona rubberstamp` | Ogni gate approvato; il controllo di coerenza rifiuta una specifica incompleta. |
| pm | `magister demo pm` | Il validatore rifiuta una prima bozza di stato non fondata sui dati; la revisione parte. |
| sdlc | `magister demo sdlc --persona careful` | Una richiesta di modifica diventa una pull request; prima viene rifiutata una patch che toglie l'arrotondamento. Solo Linux (altrove un Codespace). |
| sdd | `magister demo sdd --persona careful` | Sviluppo guidato dalla specifica: si pubblica solo quando ogni criterio di accettazione ha un controllo che passa. Solo Linux (altrove un Codespace). |
| hr | `magister demo hr` (`--lang it` per i dati in italiano) | Un giro di selezione che si limita a proporre, su candidati sintetici: nessun punteggio, nessuna classifica, decide una persona. |

`magister demo` senza nome elenca le demo installate. La storia di ogni pack è nel suo README
sotto [packs/](../packs/) e in [Casi d'uso](use-cases.it.md).

## Facoltativo: un'esecuzione con un modello reale

Solo se vuoi, con **la tua chiave API**. Costa denaro vero, anche se poco. Gli adattatori sono
stati costruiti contro un finto server locale; solo Anthropic è stato chiamato davvero, e con
lui la demo data arriva fino in fondo ([primo test con un provider reale](real-provider-test.md),
in inglese). Gli altri provider non sono verificati, quindi qui il tuo
riscontro vale di più.

```powershell
.venv\Scripts\python -m pip install -e ".[live]"
copy magister.models.example.yaml magister.models.yaml   # Linux e macOS: cp; il file è ignorato da git
# togli il commento a un provider in magister.models.yaml, imposta budget_usd e prices, poi la sua chiave:
$env:GROQ_API_KEY = "..."
.venv\Scripts\magister models list                        # la chiave c'è? (non la stampa mai)
.venv\Scripts\magister models check --provider groq       # una piccola chiamata vera: ok o errore, latenza, costo
.venv\Scripts\magister demo data --live --provider groq   # budget del run: il caso peggiore della linea
```

Ti proteggono due tetti: `budget_usd` per provider nel file dei modelli e `--budget-usd` per
esecuzione. Prima di ogni chiamata il motore calcola il caso peggiore della chiamata e tira
l'Andon invece di superare il budget: un budget di esecuzione più basso di quanto serve alla
linea la ferma prima, per scelta. Senza `--budget-usd`, il budget è il caso peggiore della linea
con quel modello, stampato all'avvio; un `--budget-usd` più basso viene rifiutato a meno di
`--allow-low-budget`. Un modello senza prezzo nel tuo file non viene mai
considerato gratuito. Dettagli: [Real models](models.md) · [Modelli per stazione](models.it.md).

## Che cosa è beta, e che cosa no

Pronto da giudicare: gate, separazione dei compiti, Andon, budget, catena di audit e sua
verifica, controlli deterministici, Control Room con la demo guidata, i sei pack di riferimento,
report dei costi (`magister costs report`).

Tieni presente che su un server demo la separazione dei compiti è mostrata, non garantita: i
token di tutte le persone della demo sono sulla pagina, quindi chi presenta può agire come
chiunque, e le esecuzioni lì sono segnate come *DEMO run*, mai prova di nulla
([Guarantees](guarantees.md), punto 10). Il motore fa decidere una persona simulata solo in
un'esecuzione demo con modello simulato.

Non pronto per lavoro vero: nessuna sandbox per gli handler, nessun single sign-on nativo, stato
delle esecuzioni in memoria se non attivi la persistenza, archivio Postgres sperimentale,
artefatti Kubernetes provati solo in CI, provider reali non ancora esercitati, nessuna revisione
legale della mappatura sull'AI Act. L'elenco completo, area per area:
[Prontezza per la produzione](production-readiness.it.md). Che cosa il motore garantisce oggi, e
che cosa no: [Guarantees](guarantees.md).

## Il tuo riscontro

Rispondi nel [modulo di valutazione](https://github.com/ViciusLio/Magister/issues/new?template=evaluation-feedback.yml)
(una issue di GitHub; fa le stesse domande). Vanno benissimo risposte brevi, anche in italiano.

- [ ] **Il valore è chiaro?** Dopo 30 minuti sapresti spiegare a un collega a che cosa serve
      Magister?
- [ ] **Lo useresti?** Sì, no, o a quali condizioni.
- [ ] **Per quale processo?** Un processo reale del tuo team in cui agenti più gate umani
      aiuterebbero.
- [ ] **Che cosa manca?** Perché quel processo funzioni.
- [ ] **Che cosa ti ha confuso?** Parole, passi, schermate, errori.
- [ ] **Che cosa blocca l'adozione nella tua azienda?** Sicurezza, aspetti legali, costi, o
      altro.
- [ ] Il tuo sistema operativo, e come l'hai eseguito (Windows, Linux, macOS, Codespace).
