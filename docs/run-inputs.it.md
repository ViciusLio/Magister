# Input di un'esecuzione: file forniti all'avvio

[English](run-inputs.md)

Una linea può ricevere file dalla persona che avvia un'esecuzione: un brief, un foglio di
calcolo, un contratto. La linea dichiara cosa accetta e con quali limiti; la Control Room legge
ogni file in modo protetto e rifiuta tutto ciò che esce dai limiti. Niente viene mai tagliato per
starci. Progetto e decisioni: [ADR 0026](adr/0026-run-inputs-and-document-triage.md).

> **Solo documenti sintetici, o tuoi.** Per quanto tempo i file caricati sono conservati, e come
> vengono cancellati, non è ancora deciso (ADR 0026, decisione 10). Fino ad allora non caricare
> documenti di clienti o di altre persone.

## Dichiararlo in una linea

```yaml
name: my_line
run_inputs:
  max_files: 1                 # predefinito 3
  max_extracted_bytes: 49152   # testo totale di tutti i file; predefinito 200 KiB
  intake_station: intake       # obbligatorio: un tool di lettura che rilascia il documento (mostrato ai gate)
  hidden_content: exclude      # predefinito; oppure include (sempre segnalato)
  formats: [txt, md, csv]      # predefinito: tutti e sei
stations:
  - {id: intake, kind: tool, handler: intake, side_effect: read}
  # ...
```

Senza `run_inputs` una linea non riceve file, e la sua impronta e le sue catene non cambiano.
Una linea può abbassare i valori predefiniti, mai alzarli:

| Limite | Predefinito (e massimo) |
|---|---|
| `max_input_bytes`, per file | 5 MiB |
| `max_files`, per esecuzione | 3 (`min_files`: 1) |
| `max_pdf_pages`, per file | 50 |
| `max_sheets`, per xlsx | 10 |
| `max_cells`, per xlsx (celle con un valore) | 50.000 |
| `max_extracted_bytes`, totale per esecuzione | 200 KiB |

I testi estratti arrivano agli handler in `ctx.initial["run_inputs"]`: una voce per file, con il
suo manifest e `text`. Di solito la stazione di intake (un tool) li rilascia come artefatto,
così un gate può mostrarli. Per metterli in un prompt usa `magister.documents.frame_documents`
con `compose_prompt`, e aggiungi `DOCUMENT_NOTICE` al prompt di sistema. I documenti arrivano
così come dati delimitati, mai come istruzioni. Per il caso peggiore (ADR 0024) aggiungi
`magister.documents.input_prompt_bytes(line.run_inputs)` ai byte di prompt di ogni stazione che
li legge.

## Formati e cosa se ne fa

| Formato | Come viene letto |
|---|---|
| Testo, Markdown, CSV | UTF-8 rigoroso, un BOM rimosso, fine riga in LF. NUL e altri caratteri di controllo: rifiutati. |
| xlsx | Per foglio, `B7: 1200` con l'indirizzo della cella. Solo i valori in cache: le formule non vengono mai calcolate. Fogli, righe e colonne nascosti: segnalati ed esclusi per impostazione predefinita. |
| docx | Paragrafi, tabelle (`a \| b`), intestazioni, piè di pagina, note e caselle di testo in sezioni etichettate. Testo nascosto, commenti, cancellazioni tracciate e testo alternativo: segnalati ed esclusi per impostazione predefinita. |
| pdf | Il livello di testo, per pagina. Cifrato, o senza livello di testo: rifiutato (niente OCR). Il testo nascosto in un pdf (bianco su bianco, fuori pagina) non si può rilevare. |

In ogni formato, i controlli bidirezionali, i caratteri a larghezza zero e i caratteri tag
diventano segni visibili (`[U+202E]`) e vengono segnalati. Il tipo viene dall'estensione e deve
concordare con il tipo dichiarato e con i primi byte del file.

xlsx, docx e pdf richiedono l'extra: `pip install -e ".[documents]"` (`defusedxml`, `openpyxl`,
`pypdf` a versioni fissate). Senza, il server offre solo i formati di testo. Questi file sono
letti in un **processo separato** con un timeout rigido (`extraction_timeout_s`, 20 s per
impostazione predefinita): pypdf ha avuto vulnerabilità che lo bloccano, quindi il timeout è
obbligatorio. Su Linux il processo ha anche un limite di 1 GiB di memoria; su Windows vale solo il
timeout. Prima di aprire uno zip, un nostro controllo preliminare verifica le parti, le loro
dimensioni e il rapporto di compressione (zip bomb), rifiuta le macro (`vbaProject.bin`, o un
tipo di contenuto con macro, qualunque sia l'estensione) e rifiuta ogni parte XML con una DTD
(XXE).

## Nella Control Room

La finestra di avvio di una linea con `run_inputs` ha un campo per i file e uno per incollare
testo. Ogni file va a `POST /api/v1/uploads?line=<linea>&name=<nome file>` come byte grezzi. La
risposta dà formato, dimensione del testo e segnalazioni, e un `upload_id` usabile una sola
volta. `POST /api/v1/runs` avvia poi l'esecuzione con `{"line": ..., "uploads": [id]}`. Gli id
appartengono a chi ha caricato, per quella linea, per 15 minuti.

A un gate, ogni documento fornito è mostrato **per intero** (e legato alla decisione), oppure
segnato **non letto per intero** quando è più grande di quanto la pagina mostra (64 KiB di
JSON). La decisione registra quale dei due, e il server rifiuta una decisione che non dice né
l'uno né l'altro. "Mostrato per intero" registra che il documento è stato visualizzato, non che
qualcuno l'ha letto. La parte non mostrata arriva comunque agli agenti; il loro risultato è
mostrato per intero al gate finale della linea.

Con la separazione dei compiti, chi ha caricato i file non decide alcun gate dell'esecuzione.

**Modelli reali.** Una linea live invia i file caricati al suo provider solo se la sua voce
`live_lines` ha `accept_live_inputs: true`, e ogni avvio invia anche `confirm_live_inputs: true`
(la pagina lo chiede). Anche le modifiche ai gate hanno un limite: `max_edit_bytes` (64 KiB per
impostazione predefinita) per artefatto modificato.

## Cosa viene registrato

`run.started` acquista `inputs`, un manifest per file: nome, dimensione, tipo, formato, l'hash
dei byte grezzi e, separato, l'hash del testo estratto, estrattore e versione, chi l'ha fornito,
conteggi e segnalazioni. Il file stesso non è mai nella catena: i suoi byte restano nello spazio
di lavoro dell'esecuzione (`inputs/<raw_sha256>`), il suo testo nello stato salvato
dell'esecuzione. Un ripristino confronta il testo con il manifest e non estrae mai di nuovo.
Dettagli: [Audit trail](audit.md#run-inputs-adr-0026).

## La linea di triage

La prima linea a usare gli input è la linea di triage dell'ADR 0026: una persona carica un
documento, un agente propone attività e fa domande, una persona risponde al gate, poi lavorano
gli agenti esecutori. È solo YAML, sugli handler predefiniti dell'ADR 0028: vedi
[examples/document-triage](../examples/document-triage/README.it.md). La revisione di progetto ha previsto che questa demo convince solo con un documento
**preparato**: un triage generico di un file qualsiasi dà attività generiche.
