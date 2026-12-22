# Salvare i risultati approvati

[English](save-results.md)

Una linea scritta solo in YAML può salvare il risultato approvato come file Markdown in una
cartella. Una seconda persona approva esattamente il testo che viene salvato. Progetto e decisioni:
[ADR 0031](adr/0031-connector-contract.md).

> Beta. Usa documenti sintetici o tuoi: conservazione e cancellazione di ciò che viene salvato non
> sono ancora decise, e spettano a chi possiede la cartella.

## Provarlo in cinque minuti

Serve la Control Room con due persone: una avvia l'esecuzione, l'altra approva. Prima configurala
([Control Room](control-room.md#run-it), in inglese); bastano una persona con ruolo `manager` e una
con ruolo `validator`.

1. **Crea la cartella.** Magister non la crea mai.

   ```powershell
   New-Item -ItemType Directory D:\Magister\approved
   ```

2. **Indicala al server**, in `server.yaml`:

   ```yaml
   workspace_dir: ./runs
   persist_runs: true                  # un risultato approvato sopravvive a un riavvio
   connectors:
     results:                          # il nome che usa la linea
       kind: folder
       label: Approved document briefs # ciò che vedono le persone; il percorso non si vede mai
       write: 'D:\Magister\approved'   # un percorso assoluto che esiste già
       lines: [document_brief]         # solo queste linee possono usarlo
       # max_write_bytes: 65536        # facoltativo, al massimo 262144
   line_files:
     - file: examples/document-brief/document-brief.line.yaml
       answers: examples/document-brief/document-brief.answers.yaml
   ```

   I percorsi in `line_files` sono relativi a `server.yaml`.

3. **Controlla la cartella.** Il comando scrive un file vuoto e lo toglie.

   ```powershell
   magister connectors check --config server.yaml
   ```

4. **Avvia il server**, entra come prima persona, scegli *Document brief* e carica
   [library-hours.md](../examples/document-brief/library-hours.md), un documento sintetico.

5. **Entra come seconda persona** e apri il gate. La sezione *Il file che questa approvazione
   salva* mostra la destinazione, il nome del file e tutto il testo. Premi **Approva e salva**.

La pagina dell'esecuzione dice poi che il file è stato salvato, con nome e SHA-256.

## La parte della linea che salva

```yaml
  - id: brief_review
    kind: gate
    reviews: [brief]
    on_reject: brief

  - id: save
    kind: tool
    side_effect: external
    handler: builtin.save
    inputs: [brief]
    save:
      to: results                          # un connettore configurato da chi ospita
      artifact: brief                      # ciò che produce la stazione in ingresso
      name: document-brief                 # facoltativo, l'inizio del nome del file
      fields: [title, summary, open_points] # facoltativo, l'ordine; deve nominare ogni campo
```

`magister check` carica la linea e la rifiuta se:

- nessun gate rivede la stazione che `save` legge. Vale anche per una linea senza AI;
- `save` non è l'ultima stazione, o ce ne sono due;
- la linea ha `separation_of_duties: false`;
- lo schema della risposta è annidato. La prima versione salva testi, numeri, booleani e liste di
  questi.

Una linea può solo nominare un connettore. La cartella, il limite e le linee ammesse stanno nella
configurazione del server, che una linea non può cambiare.

`magister run` rifiuta una linea che salva: da riga di comando ognuno dichiara da sé chi è, quindi
lì un'approvazione non prova nulla.

## Com'è fatto il file

Un titolo per ogni campo, poi il suo testo o la sua lista. La punteggiatura che Markdown
interpreterebbe è neutralizzata, quindi il testo di un documento resta testo: non può diventare un
link, un'immagine o un titolo. I caratteri che uno schermo nasconde sono scritti in modo visibile,
per esempio `[U+202E]`. Se ha partecipato un'AI, il file finisce con *Prepared with AI assistance
and approved by a person.* ("Preparato con l'aiuto dell'AI e approvato da una persona").

Il nome è `<nome>-<prime 16 cifre dello SHA-256>.md`. Non contiene mai testo del documento o del
modello.

## Chi può approvare

- Non chi ha avviato l'esecuzione.
- Non chi ha modificato il testo, in una qualsiasi delle sue versioni. Vale anche se dopo lo modifica
  un altro: se Anna modifica e poi Bruno modifica, nessuno dei due può approvare. Approva una terza
  persona, oppure qualcuno rifiuta e l'agente riscrive il testo. Se i revisori sono solo due,
  accordatevi su chi modifica.
- Una modifica non salva mai nulla. Riapre il gate.

## Quando non funziona

Magister non sovrascrive mai e, dopo un riavvio, non ripete mai una scrittura da solo.

| La pagina dice | Che cosa significa | Che cosa fare |
|---|---|---|
| *Il file approvato non è stato salvato. Non è stato scritto nulla.* | La cartella manca, è piena o non è scrivibile, oppure un altro file ha quel nome | Risolvi la causa. Un manager rilascia l'Andon: viene salvato lo stesso file, senza una nuova approvazione. Funziona anche dopo un riavvio |
| *La cartella non è più quella aperta dal server* | È stata cancellata e ricreata | Riavvia il server, poi rilascia l'Andon |
| *Non è certo che il file approvato sia stato salvato* | Non è stato possibile confermare l'esito | Cerca il nome mostrato e confronta lo SHA-256. Se il contenuto è sbagliato, sposta il file. Poi rilascia l'Andon |
| *L'esecuzione è finita prima di confermare il salvataggio* | Il server si è fermato durante il salvataggio, o non ha potuto registrarne l'esito | Cerca il file. Se non c'è, avvia una nuova esecuzione |

Dopo tre tentativi falliti l'esecuzione finisce come fallita.

Per confrontare uno SHA-256:

```powershell
Get-FileHash D:\Magister\approved\document-brief-0123456789abcdef.md
```

Un arresto improvviso può lasciare un file `.magister-*.tmp`. `magister connectors check` lo elenca.
Può contenere testo approvato, quindi una persona lo guarda e lo toglie.

## La cartella

- Un percorso assoluto su un disco locale. Le cartelle di rete (`\\server\share`, unità mappate)
  sono rifiutate. **Su Linux e macOS una condivisione di rete montata non viene riconosciuta**:
  non usarla.
- Non attraverso un link o una giunzione, non la radice di un disco.
- Non l'area di lavoro, né una cartella che contiene, o sta dentro, l'area di lavoro, il database,
  la configurazione, una cartella di segreti o la cartella di un altro connettore.
- Su Windows, mentre il server è in funzione, la cartella non si può rinominare o togliere.
- Un connettore serve linee simulate o linee reali (`<nome>_live`), mai entrambe: i risultati
  inventati non finiscono tra quelli veri. Un server demo (`--demo`) rifiuta i connettori.

## Che cosa non promette

- **Un file nella cartella non è la prova di un'approvazione.** Chiunque possa scrivere lì può
  aggiungerne uno. La prova è lo SHA-256 in una catena di audit verificata
  ([Audit trail](audit.md), in inglese).
- Chi controlla la cartella superiore, o l'account con cui gira il server, può deviare o cambiare i
  file.
- Un handler Python può ancora scrivere file da solo. Questa pagina riguarda solo `builtin.save`.
- Non provati: cartelle sincronizzate da OneDrive o simili, e antivirus che bloccano i file nuovi.
