# Segni vitali di una linea

*[English](vitals.md)*

`magister vitals` legge un database di audit e risponde a "come sta questa linea?" con quattro segni:
come finiscono le run, quali sono aperte e dove sono ferme, quanto aspetta il lavoro a ogni gate, e quali
fermate e scritture di file richiedono qualcuno. Lavora offline, legge soltanto e non conserva nulla
([ADR 0032](adr/0032-vital-signs-of-a-line.md), in inglese).

> **Non giudica le persone.** I segni descrivono la linea. Non usarli per valutare, confrontare o
> classificare qualcuno. Misurare come il lavoro passa tra le persone può essere considerato controllo dei
> lavoratori, che molti Paesi limitano: **se riguarda il lavoro di dipendenti, prima serve una verifica
> legale** sullo scopo, su chi vede l'output, su quanto a lungo si conserva e sulla possibilità stessa di usare
> `--include-small-groups`. Questa pagina non è un parere legale.

```bash
magister vitals [--db magister.db] [--line NOME] [--since DATA] [--runs real|mixed|rehearsal]
                [--key-file FILE] [--include-small-groups] [--format text|json]
```

## Esempio

**ESEMPIO, DATI SIMULATI.** Output vero del comando su sette run di `magister demo data` (modello
simulato e persone simulate, quattro personaggi), copiate in un solo database:

```text
Vital signs of the line, not of people. Runs shown: rehearsal 7
Runs not shown: real 0, mixed 0.
Global Andon (simulated people): none.
Signatures not checked (no --key-file).
No times: a rehearsal's clock is not a real one.

retail_sales_consolidation: runs 7, versions of the line 1
1 Ends         completed 2   failed 2   rejected 2   open 1
               failed at catalogue: 2, 2 after an approval
               rejected at gate_publish: 2
2 Open runs    retail-absent-seed7  waiting at gate gate_profile
3 Gate waits   gate_profile  6 decided, 1 open, asked again 0
               gate_rules  8 decided, 0 open, asked again 2
               gate_publish  6 decided, 0 open, asked again 0
4 Stops        none
  Writes       none

Cost, rework and decisions by station: magister costs report
```

## I quattro segni, e che cosa farne

| Segno | Che cosa dice | Che cosa puoi decidere |
|---|---|---|
| **1 Ends** (esiti) | Quante run sono completate, fallite, respinte o aperte; a quale stazione si sono fermate quelle fallite, e quante dopo che una persona aveva già approvato qualcosa | Quale stazione sistemare per prima. Se a fallire è stato un controllo che ha rifiutato, spostarlo prima del gate |
| **2 Open runs** (run aperte) | Ogni run senza record di chiusura, dove è ferma e l'età del suo ultimo record | Chi deve agire oggi: decidere un gate, rilasciare un Andon, far ripartire una run morta |
| **3 Gate waits** (attese ai gate) | Per ogni gate: richieste decise e aperte, quante hanno chiesto di nuovo lo stesso gate nella stessa run, e attesa mediana, minima e massima | Aggiungere un approvatore, avvisare in altro modo, unire o spostare un gate |
| **4 Stops, Writes** (fermate e scritture) | Fermate Andon per causa, con la più lunga; risultati salvati, non scritti o incerti | Sistemare il budget o il connettore; cercare un file a mano |

I conteggi non diventano mai percentuali: con poche run una percentuale sembra più sicura di quanto sia.
Denaro, rilavorazioni e decisioni per stazione sono in [`magister costs report`](finops.it.md).

## Come leggerlo

- **Run vere e simulate non si mescolano mai.** Ogni chiamata mostra un gruppo. `real` (predefinito): modello
  vero e persone vere. `rehearsal`: modello simulato con persone simulate, oppure una run demo. `mixed`: il
  resto. L'intestazione conta i gruppi non mostrati.
- **Nessun tempo nelle prove simulate**: il loro orologio avanza di un secondo per record.
- **Le attese sono tempo trascorso**, notti e fine settimana compresi. Accanto: quante sono finite in un giorno
  successivo, quante hanno toccato un sabato o una domenica, quante si sono sovrapposte a un Andon. I giorni
  seguono il fuso orario della macchina che esegue il comando, stampato nell'intestazione. Magister non
  conosce gli orari di lavoro di nessuno.
- **Una mediana richiede 5 richieste decise.** Quelle ancora aperte sono contate accanto. Una richiesta mai
  decisa in una run ormai finita non è mostrata.
- **"With no stop record"**: la run è fallita e la sua catena non dice dove. Succede a una run che non si è
  potuta ripristinare dopo un riavvio.
- **"By a person"** è un Andon tirato da qualcuno. Il motivo scritto non è mai stampato. L'Andon globale si
  legge dalle catene di controllo dei motori e compare nell'intestazione; se una di quelle catene non si
  verifica, è "unknown" (sconosciuto). I motori con persone vere e quelli con persone simulate si leggono
  separati: l'Andon globale di una demo non ferma mai una run vera.
- **"Stopped, unless the global Andon was released"** è una run in quello stato sconosciuto.
- **`--since`** esclude le run finite che erano partite prima. Quelle aperte si leggono sempre, con i loro
  gate, le fermate e le scritture, perché una vecchia non venga dimenticata.
- **"Look for the file of"** una run: la sua ultima scrittura è ignota o irrisolta. Vedi
  [Salvare i risultati approvati](save-results.it.md).

## Gate decisi da poche persone

Dove decide una persona sola, "il gate aspetta 20 ore" parla di quella persona. Perciò un gate non mostra
numeri, solo le richieste aperte, quando vi hanno deciso meno di **3** persone diverse o quando una di loro ha
deciso più della metà delle volte. Le run respinte di quella linea sono allora contate senza nominare alcun gate.

`--include-small-groups` li mostra, con un avviso nell'output. Prima leggi la nota legale qui sopra.

**Questo non rende anonimo l'output.** L'attesa minima e la massima sono ciascuna la decisione di una
persona; due chiamate, prima e dopo una decisione, la isolano; un gate aperto con un solo approvatore indica
quella persona. E chi può leggere il database può leggere ogni decisione con il suo autore.

Che cosa non esce mai dal comando, in nessuna modalità: chi ha deciso, un conteggio per persona, note, motivi
e testi di errore. Stampa identificativi, codici e conteggi. Non mettere il nome di una persona
nell'identificativo di una run, di una linea o di una stazione.

## Che cosa non può dire

- Se una run aperta è viva o il suo processo è morto, o se una persona ha aperto la pagina del gate.
- Se una stazione è fallita perché un controllo ha rifiutato o per un guasto: per questo leggi la run.
- Che una catena è stata tagliata alla fine: sembra una run aperta
  ([Audit trail](audit.md#what-it-cannot-prove-alone), in inglese).
- Se un Andon globale vale ancora. La catena conserva l'ultimo "tirato" anche quando nessun motore lo tiene
  più: dopo un riavvio senza stato salvato, o quando un motore non esiste più. Con due motori veri sullo
  stesso database non si può dire di chi sia l'Andon: l'ultimo "tirato" o "rilasciato" di uno vale per tutti e
  due. L'intestazione dice allora "pulled" (tirato), e le attese da quel momento contano come "during an
  Andon". Prima di cercare chi debba rilasciarlo, guarda la Control Room.
- L'Andon globale di una run avviata dall'API Python con un valore di `people_simulated` diverso da quello del
  suo motore. Non viene abbinato a quella run: una run ferma risulta in attesa, e l'intestazione può dire
  "none" (nessuno). La Control Room e `magister run` usano sempre lo stesso valore, quindi non sono toccati.
- Le run della Control Room scritte prima che si registrasse la provenienza (ADR 0008) sembrano prove
  simulate e restano lì: una run vera può sfuggire, una simulata non passa mai per vera.

## Fiducia e stato di uscita

Solo le catene che si verificano danno numeri. Una che non si verifica è elencata con il motivo, qualunque sia
il filtro. Senza `--key-file` le firme non sono controllate, e l'intestazione lo dice; per un controllo
completo usa [`magister audit verify`](audit.md#verify-it).

| Uscita | Significato |
|---|---|
| 0 | ogni catena verificata, anche quando tutte le run sono di un altro gruppo |
| 2 | almeno una catena non si verifica: i suoi numeri sono esclusi |
| 1 | input errato: nessun database di audit, uno che [non si può leggere](audit.md#a-database-that-cannot-be-read), nessuna run, una data o un file di chiave sbagliati |

## JSON

`--format json` contiene gli stessi valori del testo, con `format: magister.vitals/1`; chiavi nuove non
cambiano il numero. I tempi sono in secondi. Un valore non mostrato è `null`, mai zero, e `withheld` dice
perché: `too_few` (meno di 5 richieste decise), `small_group` (poche persone) o `rehearsal` (mancano solo i
tempi).
