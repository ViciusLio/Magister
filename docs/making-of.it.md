# Come è stato costruito Magister

*English: [making-of.md](making-of.md)*

> **Situazione al 17 dicembre 2026, ore 18:20 (CET).** Lo sprint della beta è ancora in corso e
> dovrebbe chiudersi verso le 05:00 del 18 dicembre. Tutto quello che segue viene da ciò che a
> quell'ora era unito in `main` o aperto come pull request. Numeri ed esiti saranno aggiornati a
> fine sprint; fino ad allora, il lavoro aperto va letto come aperto.

Questa pagina racconta come è stato costruito Magister: il processo, non ogni dettaglio. Fa anche
da retrospettiva del progetto, quindi registra che cosa è andato storto accanto a che cosa è
andato bene. Ogni fatto si può controllare nella storia git, negli ADR in [`docs/adr/`](adr/) e
nelle pull request su GitHub.

## 1. L'idea

Magister nasce da una domanda: come sarebbe una fabbrica di agenti AI se le persone ne restassero
al comando, e non solo sulla carta?

Il modello è una linea di produzione. Le stazioni fanno il lavoro: alcune sono agenti AI, altre
strumenti deterministici. Tra una stazione e l'altra ci sono i **cancelli**, dove una persona con
il ruolo giusto approva, rifiuta con note o modifica. Chiunque può tirare la **corda Andon** e
fermare un'esecuzione, o tutte. Ogni artefatto porta una registrazione di audit: chi o che cosa
l'ha prodotto, da quali input, con quale modello, a quale costo, e chi l'ha approvato. Il motto è
arrivato presto e non è cambiato: *gli agenti fanno andare la linea, le persone tengono la
corda.*

Due decisioni prese all'inizio hanno dato forma a tutto il resto
([ADR 0001](adr/0001-foundations.md), 3 dicembre 2026). Primo, il nucleo non sa nulla di alcun
dominio: dati, sviluppo software o selezione del personale stanno in pacchetti separati. Secondo,
il controllo umano è strutturale. Un cancello non è un prompt che chiede a un modello di aspettare
l'approvazione; è uno stato del motore che un modello non può superare.

## 2. Dall'idea al terreno: verificare prima di pianificare

I primi due giorni di lavoro (3 e 4 dicembre) hanno prodotto il motore, il pacchetto dati, la
Control Room, gli adattatori per i modelli veri e il pacchetto di riferimento SDLC: le pull
request da #1 a #12. La sera del 4 dicembre il progetto aveva 742 test raccolti e la CI verde.

Il piano per la beta non è partito da quell'immagine. Il 16 e il 17 dicembre, prima di scrivere
codice nuovo, è stato scritto prima un piano per la produzione, e poi lo si è verificato in una
**matrice dei requisiti sul codice** di 70 righe. Ciascuna delle 29 righe segnate come coperte o
parziali è stata verificata con un file e un numero di riga come prova: 26 hanno retto, e 3 sono
state corrette (due declassate da coperte a parziali, una nota cambiata in modo sostanziale). Le
righe segnate come assenti sono state confermate con controlli a campione nel codice. Il
risultato era scomodo: **3 coperte, 26 parziali, 41 assenti**. Lo stato delle esecuzioni viveva
solo in memoria, le identità erano token statici, la catena di audit non era firmata, e nulla era
mai stato eseguito con un fornitore di AI vero. La verifica ha trovato anche una cosa che nessuno
aveva previsto: Windows era supportato solo in parte (corretto nella
[#15](https://github.com/ViciusLio/Magister/pull/15)).

Quel risultato ha cambiato il piano, e il 17 dicembre ha fissato l'obiettivo. Invece di
dichiarare il progetto "pronto per la
produzione", il traguardo è diventato una **beta, 0.1.0b1**, con una demo guidata che mostra il
motore vero con modelli e persone simulati. La produzione viene dopo, collegando servizi veri
(identità, segreti, archiviazione, firma) dietro interfacce che la beta già definisce. L'ADR 0019,
proposto nella [#26](https://github.com/ViciusLio/Magister/pull/26), lo mette per iscritto in sei
regole di compatibilità; la lista di controllo per la produzione nella stessa PR conta 6 lacune
grandi, 8 medie e 1 piccola, e dice chiaramente che la 0.1.0b1 non è pronta per la produzione.

## 3. L'approccio

Tre abitudini hanno retto il progetto.

**Le decisioni si scrivono prima di codificarle.** Ogni scelta importante è un ADR. Al momento in
cui scriviamo, gli ADR da 0001 a 0011 e lo 0018 sono in `main`, mentre 0012-0015, 0017, 0019 e
0020 sono proposti in pull request aperte. Un ADR resta *Proposed* finché l'Architetto (il
titolare del progetto) non decide. Non tutte le proposte sopravvivono: l'ADR 0005, che avrebbe
allentato un controllo, è stato **rinviato** dopo che una valutazione indipendente ha indicato la
strada più sicura ([EVALUATION-2026-12-04](adr/EVALUATION-2026-12-04.md)).

**Le garanzie stanno nel motore, non nei prompt.** A un modello non si chiede mai di comportarsi
bene; è il motore che rifiuta. Separazione dei compiti, budget che in caso di dubbio si chiudono,
cancelli legati per hash al contenuto esatto che il revisore ha visto, catene di audit che si
verificano: ognuna è codice con i suoi test. La [pagina delle garanzie](guarantees.md) dice che
cosa copre ciascuna e che cosa no.

**Decidono le persone.** [AGENTS.md](../AGENTS.md) vale per ogni modello che lavora nel
repository. Le modifiche a sicurezza, cancelli e audit passano dalla revisione di un secondo
modello, indipendente. Nessuno indebolisce un cancello, una registrazione di audit o un controllo
di sicurezza per far passare un test. Quando l'ambito o una scelta irreversibile non sono chiari,
il modello chiede alla persona.

## 4. La fabbrica che ha costruito la fabbrica

Lo sprint della beta ha usato la stessa idea che Magister propone: molti agenti che producono, una
persona che decide.

- **Una sessione di orchestrazione** teneva il piano, assegnava lavoro e numeri, e teneva un unico
  elenco delle azioni che solo il titolare poteva fare (account, segreti, impostazioni di
  pubblicazione), così il titolare non doveva cercarle tra le sessioni.
- **Molte sessioni esecutrici lavoravano in parallelo**, ciascuna nel proprio worktree git e nel
  proprio branch. Ognuna consegnava una **pull request in bozza** con la CI. Le sessioni parallele
  non condividevano mai una copia di lavoro, quindi non potevano sovrascriversi.
- **La CI giudicava ogni pull request.** In `main`, al momento in cui scriviamo, esegue 23
  controlli: test su Linux e Windows con Python dalla 3.10 alla 3.13, le suite del server e dei
  modelli veri, i test della Control Room nel browser, le demo su Windows e in un Codespace, lo
  stack della demo, il devcontainer, la build e il sito della presentazione.
- **Revisori indipendenti** leggevano gli ADR e le modifiche rilevanti per la sicurezza, separati
  dalle sessioni che li avevano scritti.
- **Il titolare, come Architetto, decideva.** Le unioni avvenivano solo su sua parola. Le domande aperte sugli ADR
  sono state raccolte in un'unica nota strutturata, e il titolare ne ha decise 16 in un solo
  messaggio. Con Remote
  Control poteva leggere una pull request e approvare dal telefono.

Le sessioni esecutrici coprivano i pacchetti (dati, specifiche, SDLC con un modello vero in una
sandbox, SDD con fasi ispirate a Kiro, gestione progetti, HR, FinOps) e il lavoro di piattaforma
(pacchettizzazione, piattaforme supportate, persistenza, la demo, la Control Room visuale e la
demo guidata, la presentazione, la documentazione, la prontezza per la produzione). Più tardi
nella giornata sono partite altre sessioni su identità e segreti, firma dell'audit, un'immagine
di produzione con un chart Helm, e osservabilità. Intorno c'erano un controller (tecnico e
FinOps), un revisore indipendente della sicurezza degli ADR, un supervisore del progetto, una
prova generale della demo, e questa retrospettiva.

## 5. Un modello per ruolo, e perché

Scegliere il modello per ruolo fa parte della disciplina dei costi, e segue la tabella di
AGENTS.md: il modello più forte dove gli errori costano, il più veloce dove il lavoro è meccanico.

| Ruolo | Modello | Perché |
|---|---|---|
| Orchestrazione, quasi tutte le esecutrici | Claude Opus 5.5 | Progettazione e codice dove una svolta sbagliata costa ore |
| Revisione indipendente della sicurezza degli ADR (con un secondo passaggio sull'archivio Postgres); lavoro ben definito: la correzione della CI della PR #13, la prova generale, l'immagine di produzione e il chart Helm, l'osservabilità | Claude Sonnet 5.5 | Un secondo modello con uno sguardo diverso per le revisioni; più economico e veloce per compiti ben definiti |
| Controller tecnico e FinOps; supervisore del progetto che verifica la coerenza tra le PR a gruppi | Claude Fable 5.2 | Il modello più capace per giudicare l'insieme: quello che nessuna PR da sola mostra |

La regola della revisione funziona solo se il revisore non è l'autore. Il 4 dicembre la
valutazione degli ADR da 0004 a 0007 è stata fatta da un secondo modello indipendente dagli
autori; nello sprint, le revisioni degli ADR sono andate a un modello diverso da quello che li
aveva scritti.

I ruoli sopra le esecutrici hanno trovato cose che nessuna esecutrice poteva vedere. Il
controller ha scoperto che la metrica FinOps premiava chi approva tutto: un validatore che approva
sempre faceva sembrare migliori i numeri. Il supervisore, leggendo le PR aperte a gruppi, ha
trovato un buco in una garanzia che compare solo quando due PR si combinano, e che in ciascuna da
sola è invisibile. E due modelli indipendenti, Sonnet e Fable, hanno trovato separatamente gli
stessi due problemi di garanzia: l'accordo tra revisori che non si sono parlati è ciò che rende
una scoperta degna di essere presa sul serio.

## 6. La cronologia dello sprint

Orari CET. Le pull request sono su
[github.com/ViciusLio/Magister](https://github.com/ViciusLio/Magister/pulls?q=is%3Apr).

| Quando | Che cosa |
|---|---|
| 3 dic, 20:56 | Primo commit: governo del progetto, roadmap, [ADR 0001](adr/0001-foundations.md) |
| 3-4 dic | Motore, pacchetto dati, Control Room, adattatori per modelli veri, pacchetto SDLC ([#1](https://github.com/ViciusLio/Magister/pull/1)-[#12](https://github.com/ViciusLio/Magister/pull/12)) |
| 16-17 dic | Pianificazione: un piano per la produzione, poi una matrice di 70 requisiti sul codice (3 coperti, 26 parziali, 41 assenti); il 17 dic, beta 0.1.0b1 fissata come obiettivo |
| 17 dic, 15:04 | Prima PR di un'esecutrice: test onesti per piattaforma ([#15](https://github.com/ViciusLio/Magister/pull/15)) |
| 15:04-15:43 | Aperte pacchettizzazione [#17](https://github.com/ViciusLio/Magister/pull/17), demo [#16](https://github.com/ViciusLio/Magister/pull/16), persistenza [#18](https://github.com/ViciusLio/Magister/pull/18), SDLC con modello vero [#19](https://github.com/ViciusLio/Magister/pull/19), SDD [#21](https://github.com/ViciusLio/Magister/pull/21), specifiche [#22](https://github.com/ViciusLio/Magister/pull/22), FinOps [#23](https://github.com/ViciusLio/Magister/pull/23), PM [#24](https://github.com/ViciusLio/Magister/pull/24), HR [#25](https://github.com/ViciusLio/Magister/pull/25) |
| 15:37 | Prima si ripara `main` rosso: unita la [#20](https://github.com/ViciusLio/Magister/pull/20) |
| 16:01-16:26 | Aperte prontezza per la produzione [#26](https://github.com/ViciusLio/Magister/pull/26), confronto con Orca [#27](https://github.com/ViciusLio/Magister/pull/27), Control Room visuale [#28](https://github.com/ViciusLio/Magister/pull/28) |
| 16:28-16:42 | Il titolare unisce [#15](https://github.com/ViciusLio/Magister/pull/15), [#17](https://github.com/ViciusLio/Magister/pull/17), [#22](https://github.com/ViciusLio/Magister/pull/22), [#23](https://github.com/ViciusLio/Magister/pull/23), [#27](https://github.com/ViciusLio/Magister/pull/27), [#16](https://github.com/ViciusLio/Magister/pull/16), [#24](https://github.com/ViciusLio/Magister/pull/24) |
| 17:17 | Unito il sito con presentazione e dimostrazione ([#29](https://github.com/ViciusLio/Magister/pull/29)) |
| 18:03 | Aperto l'aggiornamento della documentazione ([#30](https://github.com/ViciusLio/Magister/pull/30)) |
| sera | Al lavoro le sessioni su identità e segreti, firma dell'audit, immagine di produzione e Helm, osservabilità, controller, supervisore e prova generale |
| ~05:00, 18 dic | Fine prevista dello sprint *(da aggiornare)* |

## 7. Che cosa è andato storto, e come l'abbiamo corretto

- **Un "cliente" che non esisteva.** All'inizio l'orchestratore ha dato per scontato che il
  lavoro fosse per un cliente e ha cominciato a pianificare intorno alle sue esigenze. Il titolare
  l'ha corretto: non c'è nessun cliente, e l'unico criterio è ciò che serve alla libreria. Il
  piano è stato riscritto su questa base.
- **Docker su un PC che non ce l'ha.** L'orchestratore ha dato per scontato di avere Docker in
  locale. Il titolare ha detto che su questo PC non c'è. I container si sono spostati su GitHub Codespaces e nella
  CI, e la demo ha avuto un percorso senza Docker per Windows
  ([#16](https://github.com/ViciusLio/Magister/pull/16)). Ora la CI esegue entrambi i percorsi,
  così il copione della demo non può allontanarsi dalla realtà.
- **Un `main` rosso.** Una nuova versione di mypy ha rotto il controllo dei tipi del pacchetto
  dati, e ogni pull request partiva rossa. Invece di accumulare correzioni nei branch delle
  funzionalità, una PR piccola ([#20](https://github.com/ViciusLio/Magister/pull/20)) l'ha
  sistemato per prima, senza cambiare comportamento, e gli altri branch si sono riallineati su un
  `main` verde. Era già successo il 4 dicembre con una versione di OpenTelemetry; quel vincolo
  ([#14](https://github.com/ViciusLio/Magister/pull/14)) è stato chiuso quando non serviva più.
- **Test che mentivano sulle piattaforme.** Su Windows alcuni test fallivano per motivi estranei a
  Magister (privilegi per i link simbolici, niente `fcntl`, niente sandbox POSIX). Ora vengono
  saltati con un motivo dichiarato, e nuovi test dimostrano il rifiuto sugli host non supportati
  ([#15](https://github.com/ViciusLio/Magister/pull/15)).
- **Numeri di ADR in collisione.** Sessioni parallele prendevano lo stesso numero libero nello
  stesso momento. Era già successo il 4 dicembre (l'ADR dell'SDLC è stato rinumerato 0011). Nello
  sprint i numeri li ha assegnati l'orchestratore; lo 0016 è rimasto libero perché una sessione
  poteva averlo preso.
- **Una demo che confondeva chi la vedeva per la prima volta.** In una prova, un rifiuto per
  separazione dei compiti (chi avvia un'esecuzione non può approvarla) e un rifiuto deterministico
  della pubblicazione erano corretti, ma sembravano guasti, il secondo mostrato come errore
  grezzo. Ne è nata una modalità guidata con suggerimenti al passaggio del mouse nella Control
  Room visuale ([#28](https://github.com/ViciusLio/Magister/pull/28)).
- **Formati senza versione, vincoli senza limite.** La revisione prima dell'unione ha trovato
  output JSON senza identificativo di formato e una dipendenza senza limite superiore. I pacchetti
  specifiche, PM e FinOps hanno ricevuto identificativi di formato versionati, e il pacchetto PM
  un vincolo limitato (`magister>=0.1.0b1,<0.2`), prima di essere uniti.

## 8. Che cosa abbiamo misurato

Calcolato con `gh` e `pytest --collect-only` all'ora indicata sopra. Qui non c'è nulla di
stimato.

| Misura | Valore |
|---|---|
| Pull request in totale | 30: 19 unite, 8 aperte, 3 chiuse senza unirle |
| Pull request aperte nello sprint (17 dic) | 16 (dalla #15 alla #30): 9 unite, 7 aperte in bozza |
| Commit datati 17 dic nella storia di `main` | 52 |
| Controlli CI su `main` (commit `1234e8f`) | 23, tutti superati; 9 il 4 dicembre |
| CI sulle PR aperte dello sprint | tutti i controlli superati tranne un fallimento sulla [#28](https://github.com/ViciusLio/Magister/pull/28), ancora da correggere |
| Test raccolti su `main` | 894 (nucleo 564, dati 116, SDLC 93, specifiche 67, PM 54) |
| Test raccolti il 4 dicembre (`1fd688e`) | 742 (nucleo 536, dati 115, SDLC 91) |
| ADR | 12 in `main`, altri 7 proposti in PR aperte |

I test aggiunti dalle pull request aperte non sono contati finché non vengono unite.

## 9. Lezioni, e che cosa faremmo diversamente

- **Verificare prima è servito.** La matrice dei requisiti ha richiesto tempo, e ha cambiato
  l'obiettivo. Senza, lo sprint avrebbe inseguito un'etichetta "pronto per la produzione" che il
  codice non poteva sostenere.
- **Le affermazioni sono ipotesi, anche le nostre.** Le descrizioni altrui degli strumenti, e le
  nostre prime supposizioni (un cliente, Docker), sono state trattate come cose da verificare. Il
  confronto con Orca ([#27](https://github.com/ViciusLio/Magister/pull/27)) cita una prova per
  ogni affermazione per lo stesso motivo.
- **"Sostituibile" vuol dire due implementazioni.** Un'interfaccia conta come sostituibile solo
  quando i test di contratto passano su due implementazioni. Una sola implementazione dietro un
  Protocol è una speranza.
- **Scrivere le previsioni prima dei risultati.** La regola di lavoro era annotare il numero
  atteso (test, un costo, un rifiuto) prima di eseguire, così il risultato poteva smentirlo. La
  prossima volta va scritta nell'incarico di ogni sessione esecutrice, così non dipende
  dall'abitudine.
- **Assegnare i numeri condivisi centralmente fin dall'inizio.** Numeri di ADR, porte e nomi di
  file che più sessioni toccano vanno distribuiti dall'orchestratore prima che il lavoro cominci,
  non sistemati dopo una collisione.
- **Riparare `main` prima di aprire il ventaglio.** Un `main` rosso moltiplica il suo costo per il
  numero di branch paralleli. La prossima volta la CI di `main` si controlla, e si ripara, prima
  che parta la prima sessione esecutrice.
- **Provare la demo su qualcuno che non l'ha mai vista.** La modalità guidata è nata da una sola
  prova con una persona nuova. Quella prova deve arrivare prima.
- **Le PR in bozza e l'elenco unico del titolare scalano; l'attenzione no.** Tante PR insieme
  costano poco agli agenti e molto a chi rivede. Raggruppare le unioni per rischio ha aiutato;
  in alcune aree, unità più grandi ma comunque rivedibili avrebbero aiutato di più.

## 10. Che cosa viene dopo

La beta è una dimostrazione su un motore vero, con modelli e persone simulati per impostazione
predefinita. La strada verso la produzione è nella
[#26](https://github.com/ViciusLio/Magister/pull/26): tenere le interfacce, sostituire quello che
c'è dietro. L'ordine segue la dimensione delle lacune: stato persistente
([#18](https://github.com/ViciusLio/Magister/pull/18)), fornitori veri di identità e segreti,
teste della catena di audit firmate, un'immagine di produzione e un chart Helm separati dalle
immagini della demo, osservabilità con livelli di servizio, e gli adattatori per i modelli
provati con fornitori veri. Ogni passo segue lo stesso ciclo della beta: un ADR, una PR in bozza,
la CI, una revisione indipendente, e la decisione del titolare.

*Da aggiornare a fine sprint con i numeri finali e l'esito.*
