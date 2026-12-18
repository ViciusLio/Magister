# Come è stato costruito Magister

*English: [making-of.md](making-of.md)*

> **Situazione al 18 dicembre 2026, ore 04:15 CET, alla fine dello sprint della beta.** `main` è
> a `09ed206`. Una prima versione di questa pagina è stata scritta a metà sprint (17 dicembre,
> 18:20) e aggiornata con i numeri finali e l'esito.

Come è stato costruito Magister: il processo, non ogni dettaglio. È anche la retrospettiva del
progetto, quindi registra che cosa è andato storto accanto a che cosa è andato bene. Ogni fatto
si può controllare nella storia git, negli [ADR](adr/) e nelle pull request.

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
dichiarare il progetto "pronto per la produzione", il traguardo è diventato una **beta,
0.1.0b1**, con una demo guidata che mostra il motore vero con modelli e persone simulati. La
produzione viene dopo, collegando servizi veri (identità, segreti, archiviazione, firma) dietro
interfacce che la beta già definisce. L'ADR 0019, accettato con la
[#26](https://github.com/ViciusLio/Magister/pull/26), lo mette per iscritto in sei regole di
compatibilità; la [lista di controllo per la produzione](production-readiness.it.md) nella stessa
PR conta 6 lacune grandi, 8 medie e 1 piccola, e dice chiaramente che la 0.1.0b1 non è pronta per
la produzione.

## 3. L'approccio

Tre abitudini hanno retto il progetto.

**Le decisioni si scrivono prima di codificarle.** Ogni scelta importante è un ADR. A fine sprint
`main` contiene 22 ADR (da 0001 a 0023; lo 0016 non è mai stato usato): 18 accettati, 3 ancora
proposti (0010, 0011, 0018) e 1 rinviato. Un ADR resta *Proposed* finché l'Architetto (il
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
- **La CI giudicava ogni pull request.** Sul `main` finale sono passati 42 controlli: test su
  Linux e Windows con Python dalla 3.10 alla 3.13, le suite del server e dei modelli veri, le
  suite di contratto, i test della Control Room nel browser, le demo su Windows e in un Codespace,
  lo stack della demo, il devcontainer, la build, i link e il sito della presentazione. A metà
  strada la [#40](https://github.com/ViciusLio/Magister/pull/40) ha fatto eseguire a ogni pull
  request solo i job che le sue modifiche possono toccare.
- **Revisori indipendenti** leggevano gli ADR e le modifiche rilevanti per la sicurezza, separati
  dalle sessioni che li avevano scritti.
- **Il titolare, come Architetto, decideva.** Le unioni avvenivano solo su sua parola. Le domande
  aperte sugli ADR sono state raccolte in un'unica nota strutturata, e il titolare ne ha decise 16
  in un solo messaggio. Con Remote Control poteva leggere una pull request e approvare dal
  telefono.

Le sessioni esecutrici hanno costruito i pacchetti (specifiche, SDLC con un modello vero dietro un
confine di isolamento, SDD con fasi ispirate a Kiro, gestione progetti, HR, FinOps) e la
piattaforma: pacchettizzazione, persistenza, la demo guidata, identità e segreti, firma
dell'audit, un'immagine di produzione con un chart Helm, osservabilità, documentazione. Intorno
c'erano un controller, un revisore indipendente della sicurezza degli ADR, un supervisore del
progetto, una prova generale della demo, e questa retrospettiva.

## 5. Un modello per ruolo, e perché

Scegliere il modello per ruolo fa parte della disciplina dei costi, e segue la tabella di
AGENTS.md: il modello più forte dove gli errori costano, il più veloce dove il lavoro è meccanico.

| Ruolo | Modello | Perché |
|---|---|---|
| Orchestrazione, quasi tutte le esecutrici | Claude Opus 5.5 | Progettazione e codice dove una svolta sbagliata costa ore |
| Revisione indipendente della sicurezza degli ADR (con un secondo passaggio sull'archivio Postgres); lavoro ben definito: la correzione della CI della PR #13, la prova generale, l'immagine di produzione e il chart Helm, l'osservabilità | Claude Sonnet 5.5 | Un secondo modello con uno sguardo diverso per le revisioni; più economico e veloce per compiti ben definiti |
| Controller tecnico e FinOps; supervisore del progetto che verifica la coerenza tra le PR a gruppi | Claude Fable 5.2 | Il modello più capace per giudicare l'insieme: quello che nessuna PR da sola mostra |

La regola della revisione funziona solo se il revisore non è l'autore: le revisioni degli ADR sono
andate a un modello diverso da quello che li aveva scritti.

I ruoli sopra le esecutrici hanno trovato cose che nessuna esecutrice poteva vedere. Il
controller ha scoperto che la metrica FinOps premiava chi approva tutto: un validatore che approva
sempre faceva sembrare migliori i numeri. La [#38](https://github.com/ViciusLio/Magister/pull/38)
ha cambiato il rapporto perché conti ciò che è stato consegnato, non ciò che è stato approvato. Il
supervisore, leggendo le PR aperte a gruppi, ha trovato un buco in una garanzia che compare solo
quando due PR si combinano, e che in ciascuna da sola è invisibile. E due modelli indipendenti,
Sonnet e Fable, hanno trovato separatamente gli stessi due problemi di garanzia: l'accordo tra
revisori che non si sono parlati è ciò che rende una scoperta degna di essere presa sul serio.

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
| 18:31-19:02 | Unite immagine di produzione e Helm [#31](https://github.com/ViciusLio/Magister/pull/31), questa retrospettiva [#33](https://github.com/ViciusLio/Magister/pull/33), osservabilità [#32](https://github.com/ViciusLio/Magister/pull/32) |
| 19:17-20:14 | FinOps conta le consegne [#38](https://github.com/ViciusLio/Magister/pull/38); identità e segreti [#35](https://github.com/ViciusLio/Magister/pull/35) e checkpoint firmati [#37](https://github.com/ViciusLio/Magister/pull/37), con gli ADR 0021 e 0022 accettati; modelli per stazione [#44](https://github.com/ViciusLio/Magister/pull/44) |
| 19:44 | I budget dei modelli veri partono dal caso peggiore calcolato: aperta la [#45](https://github.com/ViciusLio/Magister/pull/45), alla fine ancora in attesa dell'Architetto |
| 23:18-23:55 | Ultimo gruppo: presentazione [#46](https://github.com/ViciusLio/Magister/pull/46), suite di contratto [#43](https://github.com/ViciusLio/Magister/pull/43), persona simulata imposta dal motore [#49](https://github.com/ViciusLio/Magister/pull/49), revisione finale della documentazione con la guida per chi valuta [#48](https://github.com/ViciusLio/Magister/pull/48), ultima correzione [#51](https://github.com/ViciusLio/Magister/pull/51) |
| 18 dic, 04:15 | Stato finale: `main` a `09ed206`, verde su ogni workflow |

## 7. Che cosa è andato storto, e come l'abbiamo corretto

- **Un "cliente" che non esisteva.** All'inizio l'orchestratore ha dato per scontato che il
  lavoro fosse per un cliente e ha cominciato a pianificare intorno alle sue esigenze. Il titolare
  l'ha corretto: non c'è nessun cliente, e l'unico criterio è ciò che serve alla libreria. Il
  piano è stato riscritto su questa base.
- **Docker su un PC che non ce l'ha.** L'orchestratore ha dato per scontato Docker in locale; il
  titolare ha detto che non c'è. I container si sono spostati su Codespaces e nella CI, la demo ha
  avuto un percorso Windows senza Docker ([#16](https://github.com/ViciusLio/Magister/pull/16)), e
  la CI esegue entrambi i percorsi.
- **Un `main` rosso.** Una nuova versione di mypy ha rotto il controllo dei tipi del pacchetto
  dati, e ogni pull request partiva rossa. Una PR piccola
  ([#20](https://github.com/ViciusLio/Magister/pull/20)) l'ha sistemato per prima, senza cambiare
  comportamento, e gli altri branch si sono riallineati su un `main` verde.
- **Test che mentivano sulle piattaforme.** I fallimenti solo su Windows (privilegi per i link
  simbolici, niente `fcntl`, niente sandbox POSIX) ora si saltano con un motivo dichiarato, e
  nuovi test dimostrano il rifiuto ([#15](https://github.com/ViciusLio/Magister/pull/15)).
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
- **Buchi trovati tardi, chiusi prima della fine.** Nella notte le revisioni hanno chiuso un
  puntatore non autenticato all'Andon globale, un contrassegno demo perso quando un'esecuzione
  veniva ripristinata, un fornitore di segreti duplicato, il pacchetto SDD che importava parti
  interne del pacchetto SDLC, e una persona demo simulata che solo l'interfaccia, non il motore,
  teneva dentro le esecuzioni demo ([#49](https://github.com/ViciusLio/Magister/pull/49)).
- **Anche questa retrospettiva ha rotto la CI.** Il suo primo invio ha aggiunto una presentazione
  al controllo delle presentazioni e ha fatto diventare rossi otto job di test, perché un test
  costruiva un sito senza le pagine nuove. La correzione
  ([#33](https://github.com/ViciusLio/Magister/pull/33)) è entrata prima dell'unione.
- **Anche chi controllava ha sbagliato.** I primi due rapporti a gruppi del supervisore avevano
  orari sbagliati, e uno successivo diceva che il pacchetto HR non aveva la scheda nella Guida,
  mentre l'aveva (ora la [#47](https://github.com/ViciusLio/Magister/pull/47) lo verifica con un
  test). I rapporti sul lavoro si controllano come il lavoro.

## 8. Che cosa abbiamo misurato

Calcolato con `gh` e `pytest --collect-only` su `main` a `09ed206`, confrontato con la fine del 4
dicembre (`1fd688e`) e con la fotografia a metà sprint (`1234e8f`, 17 dicembre 18:20). Qui non
c'è nulla di stimato.

| Misura | 4 dic | 17 dic, 18:20 | Fine dello sprint |
|---|---|---|---|
| Pull request in totale | 14 | 30 | 51: 46 unite, 4 chiuse senza unirle, 1 aperta |
| Aperte nello sprint (dalla #15) | - | 16 | 37: 35 unite, 1 chiusa (una sonda sul costo della CI), 1 aperta ([#45](https://github.com/ViciusLio/Magister/pull/45)) |
| Commit datati 17 dic nella storia di `main` | - | 52 | 212 |
| Controlli CI su `main` | 9 | 23 | 42 superati, 1 saltato |
| Test raccolti | 742 | 894 | 1.840 |
| Pacchetti | 2 | 4 | 6 (dati, SDLC, specifiche, PM, SDD, HR) |
| ADR in `main` | 11 | 12 | 22 (18 accettati, 3 proposti, 1 rinviato) |

Test a fine sprint, per suite: nucleo 1.285, dati 125, SDLC 129, HR 103, SDD 74, specifiche 69,
PM 55.

## 9. Lezioni, e che cosa faremmo diversamente

- **Verificare prima è servito.** La matrice ha richiesto tempo e ha cambiato l'obiettivo; senza,
  lo sprint avrebbe inseguito un'etichetta "pronto per la produzione" che il codice non poteva
  sostenere.
- **Le affermazioni sono ipotesi, anche le nostre.** Le descrizioni altrui degli strumenti e le
  nostre prime supposizioni (un cliente, Docker) sono state trattate come cose da verificare; il
  confronto con Orca ([#27](https://github.com/ViciusLio/Magister/pull/27)) cita una prova per
  ogni affermazione.
- **"Sostituibile" vuol dire due implementazioni.** Un'interfaccia conta come sostituibile solo
  quando i test di contratto passano su due implementazioni. Una sola implementazione dietro un
  Protocol è una speranza. L'archivio di audit
  ([#26](https://github.com/ViciusLio/Magister/pull/26)), lo stato delle esecuzioni e il registro
  delle spese ([#43](https://github.com/ViciusLio/Magister/pull/43)) ora hanno suite di questo
  tipo.
- **Scrivere le previsioni prima dei risultati**, così il risultato può smentirle. La prossima
  volta va nell'incarico di ogni sessione esecutrice, invece di dipendere dall'abitudine.
- **Distribuire i numeri condivisi prima che il lavoro cominci**, non dopo una collisione: numeri
  di ADR, porte, nomi di file che più sessioni toccano.
- **Riparare `main` prima di aprire il ventaglio.** Un `main` rosso moltiplica il suo costo per il
  numero di branch paralleli.
- **Provare la demo su qualcuno che non l'ha mai vista.** La modalità guidata è nata da una sola
  prova con una persona nuova. Quella prova deve arrivare prima. La prova generale finale ha
  eseguito la demo guidata da capo a fondo su `main`: un manager avvia l'esecuzione,
  un'approvazione alla cieca simulata viene rifiutata alla pubblicazione, la catena di audit si
  verifica, le viste dei costi e d'insieme leggono le stesse registrazioni.
- **Controllare chi controlla.** Anche i rapporti del supervisore e del controller contenevano
  errori. Una revisione è un'affermazione in più da verificare, non un verdetto.
- **Le PR in bozza scalano; l'attenzione no.** Tante PR insieme costano poco agli agenti e molto a
  chi rivede. Raggruppare le unioni per rischio ha aiutato; unità più grandi ma comunque
  rivedibili avrebbero aiutato di più.

## 10. Esito, e che cosa viene dopo

**Esito.** La beta 0.1.0b1 è completa nelle funzioni su `main`: sei pacchetti, la Control Room con
la demo guidata, una [guida per chi valuta](evaluate.it.md) e un modello di issue per i riscontri
della valutazione. La pacchettizzazione è pronta, ma **la pubblicazione su PyPI è sospesa** per
decisione del titolare, finché non ne avrà parlato con i colleghi: Magister si installa dal
repository, e non c'è un tag di rilascio. Una pull request è ancora aperta: la
[#45](https://github.com/ViciusLio/Magister/pull/45), che fa partire il budget di ogni ingresso con
un modello vero dal caso peggiore calcolato per la linea. È verde e aspetta la decisione
dell'Architetto.

**Dopo.** La beta è una dimostrazione su un motore vero, con modelli e persone simulati per
impostazione predefinita. La strada verso la produzione è nella
[lista di controllo](production-readiness.it.md): tenere le interfacce, sostituire quello che c'è
dietro, partendo dalle lacune più grandi. Diversi pezzi ora esistono dietro quelle interfacce
(stato delle esecuzioni persistente, fornitori di identità e segreti, checkpoint firmati e ancore
esterne, un'immagine di produzione e un chart Helm provati nella CI, osservabilità come codice);
nessuno ha girato in produzione, e nessuna linea con un modello vero è ancora stata eseguita con un
fornitore reale in questo progetto. Ogni passo segue lo stesso ciclo della beta: un ADR, una PR in
bozza, la CI, una revisione indipendente, e la decisione del titolare.
