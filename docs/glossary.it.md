# Glossario

[English](glossary.md)

Le parole di Magister, in parole semplici. Magister le prende da una fabbrica: gli agenti AI
lavorano su una linea di produzione, e le persone stanno nei punti in cui una decisione conta.
Per approfondire: [Concepts](concepts.md) e [Guarantees](guarantees.md) (in inglese).

Ogni termine ha un'ancora fissa in inglese (per esempio `glossary.it.md#gate`), la stessa della
pagina inglese. Tra parentesi il termine inglese usato nel codice e nelle schermate.

<a id="line"></a>
## Linea (line)

Un lavoro descritto come una sequenza di passaggi, scritta in un file YAML: per esempio "leggi
gli export delle vendite, puliscili, controllali, pubblicali". La linea fissa anche il budget.
Il motore controlla il file quando lo carica e rifiuta una linea che viola le sue regole.

<a id="station"></a>
## Stazione (station)

Un passaggio di una linea. Una stazione la svolge un modello AI, del codice normale oppure una
persona. Ogni stazione ha un [tipo](#kind).

<a id="kind"></a>
## Tipo (kind)

Che genere di stazione è. Ce ne sono quattro:

- **agent** (agente): un modello AI produce qualcosa (una bozza, una proposta).
- **inspector** (ispettore): un modello AI controlla il lavoro di altre stazioni e dà un parere.
- **tool** (strumento): codice normale, che con lo stesso input fa sempre la stessa cosa.
- **gate**: decide una persona.

Agenti e ispettori possono solo leggere. Solo gli strumenti possono cambiare qualcosa fuori
dalla run.

<a id="side-effect"></a>
## Effetto esterno (side effect)

Qualsiasi cosa un passaggio faccia fuori dalla run: scrivere un file, pubblicare un dataset,
mandare un messaggio, aprire una pull request. Ogni strumento deve dichiarare se legge soltanto
(`read`), scrive (`write`) o raggiunge un altro sistema (`external`). Il motore rifiuta qualsiasi
linea in cui un output AI che nessuno ha approvato possa arrivare a un passaggio `write` o
`external`.

<a id="parallel-group"></a>
## Gruppo parallelo (parallel group)

Passaggi consecutivi di una run che lavorano nello stesso momento, perché la linea lo dice
(`parallel: <nome>`, [ADR 0016](adr/0016-parallel-stations-in-one-run.md)): per esempio tre
agenti revisori che leggono lo stesso dossier. Leggono soltanto, nessuno legge l'altro e non c'è
alcun gate fra loro; niente dopo di loro parte finché non hanno finito tutti (il ricongiungimento,
join). Prima che partano, il loro caso peggiore deve stare nel budget della run; un Andon o un
membro che fallisce li ferma tutti. I loro record si alternano nell'unica catena di audit della
run.

<a id="gate"></a>
## Gate

Una fermata della linea dove una persona deve decidere: approvare, rifiutare con una nota o
modificare. Un rifiuto rimanda indietro il lavoro con la nota. Nessun agente può saltare un
gate. Nella Control Room la decisione è legata al contenuto esatto che la persona ha visto: se
nel frattempo è cambiato, la decisione non vale.

<a id="run"></a>
## Run (esecuzione)

Un'esecuzione di una linea, dall'inizio alla fine. Una run ha uno stato (in corso, in attesa a
un gate, fermata, completata, rifiutata, fallita), un costo e una propria
[catena di audit](#audit-chain).

<a id="pack"></a>
## Pack

Un pacchetto Python installato a parte che porta un dominio di business: le sue linee, il suo
codice e una demo. Il motore non conosce alcun dominio; i pack sì. Esempi su `main`: data, spec,
pm, sdlc.

<a id="andon"></a>
## Andon

La corda che ferma la linea, dal nome di quella delle catene di montaggio Toyota. Una persona può
fermare una run o tutte, in qualsiasi momento. Il motore la tira anche da solo quando la
prossima chiamata al modello potrebbe superare il [budget](#budget). Una run fermata per budget
riparte solo se qualcuno aggiunge budget.

<a id="budget"></a>
## Budget

Il massimo che una run può spendere in chiamate al modello. Prima di ogni chiamata il motore
somma quanto la run ha già speso al caso peggiore della prossima chiamata, e rifiuta la chiamata
se si supererebbe il budget. Con un modello reale anche ogni provider ha un suo tetto di spesa,
e una run senza alcun limite di spesa viene rifiutata alla partenza. Nelle demo il modello e i
suoi costi sono simulati.

<a id="audit-chain"></a>
## Catena di audit (audit chain)

Il registro di una run: ogni passaggio, chiamata al modello e decisione umana, in ordine. Ogni
voce porta l'impronta (un hash SHA-256) della voce precedente, quindi cambiare o cancellare una
voce in mezzo rompe la catena. `magister audit verify` la controlla. Da sola non può accorgersi
che l'intero database è stato sostituito o accorciato; per questo, conserva l'ultima impronta da
un'altra parte ([Audit trail](audit.md), in inglese).

<a id="provenance"></a>
## Provenienza (provenance)

Da dove viene qualcosa: quale stazione l'ha prodotto, da quali input, con quale modello e
versione, a che costo e chi l'ha approvato. Ogni run registra anche se il modello era simulato e
se le persone erano simulate, separatamente, così una prova non viene mai scambiata per lavoro
vero.

<a id="separation-of-duties"></a>
## Separazione dei compiti (separation of duties)

Nessuno approva il proprio lavoro. Chi ha avviato una run non può approvarla, chi ha modificato
qualcosa non può approvare la propria modifica, e agenti AI e account di sistema non possono mai
decidere a un gate.

<a id="architect"></a>
## Architetto (Architect)

La persona che progetta una linea: stazioni, gate, regole e budget. L'Architetto prende anche le
decisioni di progetto registrate negli ADR.

<a id="validator"></a>
## Validatore (Validator)

La persona che decide ai gate: legge quello che hanno prodotto gli agenti e lo approva, lo
rifiuta con una nota o lo modifica.

<a id="manager"></a>
## Gestore (Manager)

La persona che tiene d'occhio costi, stato e problemi, può fermare la linea (Andon) in qualsiasi
momento e può aggiungere budget per far ripartire una run fermata.
