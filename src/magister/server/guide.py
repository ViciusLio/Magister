"""The guided demo: use-case cards, a coach that says what is happening and what to do next,
and scenarios whose checklists tick themselves from the audit chain.

A presentation layer only. Nothing here calls an engine action or changes state: the
coach reads the run story (`story.py`), the line definition and the configured people, and
says in plain language what the engine would accept or refuse. The engine stays the only
judge; if this text and the engine ever disagree, the engine wins and the refusal is in
the audit trail.

Use-case cards come from packs: an optional `magister_usecase.yaml` next to a pack's code
(see `docs/packs.md`). It is read without importing the pack, validated, and capped; a
broken file is skipped and logged, never guessed.
"""

from __future__ import annotations

import importlib.util
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

import yaml

from ..audit import AuditRecord
from ..principals import Permission, Principal, PrincipalKind
from .story import money
from .visual_models import (
    Coach,
    CoachItem,
    RunStory,
    Scenario,
    ScenarioStep,
    StationState,
    UseCaseCard,
)

log = logging.getLogger("magister.server")

USECASE_FILE = "magister_usecase.yaml"
MAX_USECASE_BYTES = 64 * 1024
MAX_TEXT = 600
MAX_HINTS = 40
FIELDS = ("title", "problem", "agents", "humans", "simulated", "watch")
LANGS = ("en", "it")
DOCS = "https://github.com/ViciusLio/Magister/blob/main/"
_ID = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_DOC = re.compile(r"^docs/[A-Za-z0-9_./-]{1,120}(#[a-z0-9-]{1,80})?$")
_DEMO = re.compile(r"^magister demo [a-z][a-z0-9_-]{0,31}$")


# ===================================================================== use cases
@dataclass(frozen=True)
class UseCase:
    pack: str
    lines: tuple[str, ...]
    demo: str | None
    docs: str | None
    text: Mapping[str, Mapping[str, str]]  # lang -> field -> text
    hints: Mapping[str, Mapping[str, str]] = field(default_factory=dict)  # lang -> station
    # lang -> gate -> a suggested rejection note (what the pack's simulated script waits for)
    notes: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    # lang -> gate -> what the person decides there; lang -> what a finished run looks like
    gates: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    done: Mapping[str, str] = field(default_factory=dict)
    # lang -> station -> one plain sentence on what the station does (the factory floor)
    roles: Mapping[str, Mapping[str, str]] = field(default_factory=dict)

    def card(self, lang: str, hosted: Iterable[str]) -> UseCaseCard:
        text = self.text.get(lang) or self.text["en"]
        installed = set(hosted)
        return UseCaseCard(
            pack=self.pack,
            lines=list(self.lines),
            hosted=[k for k in self.lines if k in installed],
            demo=self.demo,
            docs_url=DOCS + (self.docs or "docs/use-cases.md"),
            hints={**(self.hints.get("en") or {}), **(self.hints.get(lang) or {})},
            notes={**(self.notes.get("en") or {}), **(self.notes.get(lang) or {})},
            gates={**(self.gates.get("en") or {}), **(self.gates.get(lang) or {})},
            done=self.done.get(lang) or self.done.get("en"),
            roles={**(self.roles.get("en") or {}), **(self.roles.get(lang) or {})},
            **{f: text[f] for f in FIELDS},
        )

    def hint(self, lang: str, station: str | None) -> str | None:
        if station is None:
            return None
        return (self.hints.get(lang) or {}).get(station) or (self.hints.get("en") or {}).get(
            station
        )


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where}: must be non-empty text")
    clean = " ".join(value.split())
    if len(clean) > MAX_TEXT:
        raise ValueError(f"{where}: longer than {MAX_TEXT} characters")
    if any(not c.isprintable() for c in clean):
        raise ValueError(f"{where}: has control characters")
    return clean


def parse_use_case(raw: Any, source: str = "?") -> UseCase:
    """Validate one use-case file's content. Raises ValueError with what is wrong."""
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise ValueError(f"{source}: expected a mapping with version: 1")
    pack = raw.get("pack")
    if not isinstance(pack, str) or not _ID.match(pack):
        raise ValueError(f"{source}: pack must be a short lower-case name")
    lines = raw.get("lines", [])
    if not isinstance(lines, list) or not all(isinstance(k, str) and _ID.match(k) for k in lines):
        raise ValueError(f"{source}: lines must be a list of line keys")
    demo = raw.get("demo")
    if demo is not None and (not isinstance(demo, str) or not _DEMO.match(demo)):
        raise ValueError(f"{source}: demo must read 'magister demo NAME'")
    docs = raw.get("docs")
    if docs is not None and (not isinstance(docs, str) or not _DOC.match(docs) or ".." in docs):
        raise ValueError(f"{source}: docs must be a path under docs/")
    text: dict[str, dict[str, str]] = {}
    hints: dict[str, dict[str, str]] = {}
    notes: dict[str, dict[str, str]] = {}
    gates: dict[str, dict[str, str]] = {}
    done: dict[str, str] = {}
    roles: dict[str, dict[str, str]] = {}
    for lang in LANGS:
        block = raw.get(lang)
        if not isinstance(block, dict):
            raise ValueError(f"{source}: missing the '{lang}' block")
        text[lang] = {f: _text(block.get(f), f"{source}: {lang}.{f}") for f in FIELDS}
        given = block.get("hints") or {}
        if not isinstance(given, dict) or len(given) > MAX_HINTS:
            raise ValueError(f"{source}: {lang}.hints must be a mapping of station ids")
        hints[lang] = {}
        for sid, hint in given.items():
            if not isinstance(sid, str) or not _ID.match(sid):
                raise ValueError(f"{source}: {lang}.hints has an invalid station id")
            hints[lang][sid] = _text(hint, f"{source}: {lang}.hints.{sid}")
        given = block.get("notes") or {}
        if not isinstance(given, dict) or len(given) > MAX_HINTS:
            raise ValueError(f"{source}: {lang}.notes must be a mapping of gate ids")
        notes[lang] = {}
        for gid, note in given.items():
            if not isinstance(gid, str) or not _ID.match(gid):
                raise ValueError(f"{source}: {lang}.notes has an invalid gate id")
            notes[lang][gid] = _text(note, f"{source}: {lang}.notes.{gid}")
        for name, into in (("gates", gates), ("roles", roles)):
            given = block.get(name) or {}
            if not isinstance(given, dict) or len(given) > MAX_HINTS:
                raise ValueError(f"{source}: {lang}.{name} must be a mapping of station ids")
            into[lang] = {}
            for sid, what in given.items():
                if not isinstance(sid, str) or not _ID.match(sid):
                    raise ValueError(f"{source}: {lang}.{name} has an invalid station id")
                into[lang][sid] = _text(what, f"{source}: {lang}.{name}.{sid}")
        if block.get("done") is not None:
            done[lang] = _text(block.get("done"), f"{source}: {lang}.done")
    return UseCase(
        pack=pack,
        lines=tuple(lines),
        demo=demo,
        docs=docs,
        text=text,
        hints=hints,
        notes=notes,
        gates=gates,
        done=done,
        roles=roles,
    )


def load_use_case_file(path: Path) -> UseCase:
    if path.stat().st_size > MAX_USECASE_BYTES:
        raise ValueError(f"{path.name}: larger than {MAX_USECASE_BYTES} bytes")
    return parse_use_case(yaml.safe_load(path.read_text(encoding="utf-8")), path.name)


def _pack_dirs() -> dict[str, Path]:
    """Top-level packages of every installed line or demo, located without importing them."""
    packages: set[str] = set()
    for group in ("magister.lines", "magister.demos"):
        for ep in entry_points(group=group):
            packages.add(ep.value.split(":", 1)[0].split(".", 1)[0].strip())
    found: dict[str, Path] = {}
    for name in sorted(packages):
        try:
            spec = importlib.util.find_spec(name)
        except (ImportError, ValueError):
            continue
        locations = list(spec.submodule_search_locations or []) if spec else []
        if locations:
            found[name] = Path(locations[0])
    return found


def discover_use_cases() -> tuple[list[UseCase], list[str]]:
    """Every installed pack's use-case card. Returns the cards and the problems found."""
    cases: list[UseCase] = []
    problems: list[str] = []
    seen: set[str] = set()
    for name, folder in _pack_dirs().items():
        path = folder / USECASE_FILE
        if not path.is_file():
            continue
        try:
            case = load_use_case_file(path)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            problems.append(f"use case of {name}: {exc}")
            continue
        if case.pack in seen:
            problems.append(f"use case of {name}: pack '{case.pack}' already has a card")
            continue
        seen.add(case.pack)
        cases.append(case)
    return cases, problems


def use_case_for(cases: Sequence[UseCase], line_key: str | None) -> UseCase | None:
    for case in cases:
        if line_key in case.lines:
            return case
    return None


# ========================================================================= coach
# One template per message and language. The page inserts the text as text.
COACH: dict[str, dict[str, str]] = {
    "en": {
        "global_andon": "The global Andon is pulled: every run is stopped until a manager or "
        "an architect releases it.",
        "starting": "The run has started; the first station is about to run.",
        "running_agent": "The agent `{station}` is working: an AI writes a draft that a person "
        "will review.",
        "running_tool": "The tool `{station}` runs a fixed, deterministic step: no AI.",
        "running_tool_write": "The tool `{station}` is writing to the outside world, using only "
        "work people approved.",
        "running_inspector": "The AI inspector `{station}` checks the work; its verdict is only "
        "advice for the person at the next gate.",
        "waiting": "Gate `{gate}` is waiting for a person to decide on the work of {work}.",
        "waiting_age": "It has been waiting {age}.",
        "who": "Who can decide: {names}.",
        "who_nobody": "Nobody configured can decide this gate: add a validator to the server "
        "config.",
        "you_sod": "You started this run, so someone else must decide (separation of "
        "duties): the buttons stay off for you. In the demo: open the Control Room in a "
        "private window and sign in as {names}.",
        "you_sod_nobody": "You started this run, so you cannot approve it (separation of "
        "duties), and nobody else may decide it.",
        "you_edited": "You edited this work, so a second person must approve it.",
        "you_can": "You can decide: Control Room, Approvals, gate `{gate}`.",
        "you_watch": "Your role does not decide gates. Managers watch cost and can pull the Andon.",
        "private_window": "That person signs in on their own computer, or, on one computer, "
        "in a private browser window (Ctrl+Shift+N) with their own token (in demo mode: see Demo "
        "people).",
        "refused": "The engine already refused {names} at this gate; the refusal is in the "
        "audit trail.",
        "tip_reject": "Reject with a note to see the agent redo the work ({left} of {max} "
        "retries left).",
        "tip_reject_last": "Retries are used up: a rejection now ends the run.",
        "tip_reject_end": "Rejecting here ends the run: it does not go back to an agent.",
        "tip_edit": "You can also correct the work yourself (edit); a second person then "
        "approves the edit.",
        "after_gate": "After this gate, `{station}` {effect}.",
        "effect_write": "writes to the outside world",
        "effect_external": "acts outside the system",
        "stopped_budget": "The budget stop fired: the next model call could have exceeded the "
        "budget, so the engine stopped before spending.",
        "stopped_andon": "The Andon stopped this run{reason}.",
        "stopped_reason": ": {reason}",
        "release": "A manager or an architect can release it in the Control Room (Andon), "
        "with a reason{names}.",
        "release_names": ": {names}",
        "completed": "Done: {decisions} gate decision(s), model cost {cost}.",
        "completed_next": "Next: check the audit chain (Audit log) or compare this run with "
        "another (Compare).",
        "failed_check": "A deterministic check stopped the run even though people approved "
        "the work: a safety net that does not depend on people.",
        "failed_agent": "An AI station failed; nothing after it ran.",
        "failed_bad_answer": "The AI station `{station}` answered, but not in the form this "
        "line requires. It was asked to correct the answer and the correction was refused too, "
        "so the engine stopped the run instead of guessing. Nothing after `{station}` ran and "
        "nothing was published.",
        "failed_model_call": "The AI station `{station}` could not get an answer from the model: "
        "the call to the provider failed (network, key, rate limit or an outage). Nothing after "
        "it ran and nothing was published.",
        "failed_provider_cap": "The provider's own spending cap refused a call of `{station}`, "
        "so nothing more was spent. Nothing after it ran and nothing was published.",
        "failed_agent_named": "The AI station `{station}` stopped with an error. Nothing after "
        "it ran and nothing was published.",
        "failed_tool_named": "The step `{station}` (no AI) refused to go on. Nothing after it "
        "ran and nothing was published.",
        "failed_next": "What now: the run cannot be resumed. To try again, {names} can start a "
        "new run (with a real model it is billed again). If the same error comes back, the line "
        "needs a fix: give the architect the technical detail.",
        "failed_next_anyone": "What now: the run cannot be resumed. To try again, start a new run "
        "(with a real model it is billed again). If the same error comes back, the line needs a "
        "fix: give the architect the technical detail.",
        "running_wait": "Nobody needs to do anything now: wait, the page updates by itself.",
        "failed_other": "The run stopped: {why}.",
        "rejected": "A person rejected the work at `{gate}` and the run ended. Nothing was "
        "published.",
        "sim_decided": "{person} (simulated person) {verb} at `{gate}`{note}. The engine "
        "checked {person} as if they had clicked; the record says the person was simulated.",
        "sim_someone": "a demo person",
        "sim_unmatched": "The simulated model has only scripted answers, and this note did not "
        "match the one it expects. Start again and use the suggested note at the gate (it says "
        "what the script waits for). With a real model any note works.",
        "sim_approve": "approved",
        "sim_reject": "rejected",
        "sim_edit": "edited",
        "ended": "The run ended: {why}.",
        "interrupted": "The server stopped while this run was active, so it cannot continue. "
        "Start a new run.",
        "unreadable": "This run's audit chain does not verify: a record was changed or "
        "removed. Nothing is shown from it.",
        "model_sim": "Model simulated: no key, no cost. The people deciding are real.",
        "model_sim_mixed": "Model simulated: no key, no cost. Real people decided, except the "
        "decisions marked as a simulated person.",
        "model_live": "Real model ({provider}): every call is billed and capped by the budget.",
        "rehearsal": "Full rehearsal: model and people are simulated.",
        "tip_andon": "The Andon stops every run at once. Sign in as a manager and try it "
        "in the Control Room (Andon), then release it.",
        "tip_compare": "Start a second run and decide differently, then compare the two.",
        "not_published": "Not published: the `{check}` check found {problems}. Approving "
        "without fixing them does not get past the deterministic check.",
        "rubber_lesson": "This is the rubber-stamp lesson: people approved, but the check does "
        "not depend on people. Start again, answer the questions and fix the work at the gates "
        "(edit), then approve.",
        "check_warn": "Before you approve: the `{check}` report shows {n} problem(s): "
        "{problems}. If you approve, `{next}` will refuse and nothing is published (the "
        "rubber-stamp lesson). Reject with a note, or go back and fix the work.",
    },
    "it": {
        "global_andon": "L'Andon globale è tirato: ogni esecuzione è ferma finché un manager o "
        "un architetto non lo rilascia.",
        "starting": "L'esecuzione è partita; la prima stazione sta per lavorare.",
        "running_agent": "L'agente `{station}` sta lavorando: un'IA scrive una bozza che una "
        "persona esaminerà.",
        "running_tool": "Lo strumento `{station}` esegue un passo fisso e deterministico: "
        "niente IA.",
        "running_tool_write": "Lo strumento `{station}` sta scrivendo verso l'esterno, usando "
        "solo lavoro approvato dalle persone.",
        "running_inspector": "L'ispettore IA `{station}` controlla il lavoro; il suo giudizio "
        "è solo un parere per chi decide al gate successivo.",
        "waiting": "Il gate `{gate}` aspetta che una persona decida sul lavoro di {work}.",
        "waiting_age": "Aspetta da {age}.",
        "who": "Chi può decidere: {names}.",
        "who_nobody": "Nessuna persona configurata può decidere questo gate: aggiungi un "
        "validatore alla configurazione del server.",
        "you_sod": "Hai avviato tu questa esecuzione, quindi deve decidere un'altra persona "
        "(separazione dei compiti): per te i pulsanti restano spenti. Nella demo: apri il "
        "Control Room in una finestra privata ed entra come {names}.",
        "you_sod_nobody": "Hai avviato tu questa esecuzione, quindi non puoi approvarla "
        "(separazione dei compiti), e nessun altro può deciderla.",
        "you_edited": "Hai modificato tu questo lavoro, quindi deve approvarlo una seconda "
        "persona.",
        "you_can": "Puoi decidere tu: Control Room, Approvazioni, gate `{gate}`.",
        "you_watch": "Il tuo ruolo non decide ai gate. I manager controllano i costi e possono "
        "tirare l'Andon.",
        "private_window": "Quella persona entra dal suo computer oppure, sullo stesso computer, "
        "in una finestra privata del browser (Ctrl+Maiusc+N) con il proprio token (in modalità "
        "demo: vedi Persone della demo).",
        "refused": "Il motore ha già rifiutato {names} a questo gate; il rifiuto è nel "
        "registro di audit.",
        "tip_reject": "Rifiuta con una nota per vedere l'agente rifare il lavoro "
        "({left} tentativi su {max} rimasti).",
        "tip_reject_last": "I tentativi sono finiti: un rifiuto ora chiude l'esecuzione.",
        "tip_reject_end": "Rifiutare qui chiude l'esecuzione: non torna a un agente.",
        "tip_edit": "Puoi anche correggere tu il lavoro (modifica); poi una seconda persona "
        "approva la modifica.",
        "after_gate": "Dopo questo gate, `{station}` {effect}.",
        "effect_write": "scrive verso l'esterno",
        "effect_external": "agisce fuori dal sistema",
        "stopped_budget": "È scattato lo stop di budget: la prossima chiamata al modello "
        "poteva superare il budget, quindi il motore si è fermato prima di spendere.",
        "stopped_andon": "L'Andon ha fermato questa esecuzione{reason}.",
        "stopped_reason": ": {reason}",
        "release": "Un manager o un architetto può rilasciarla nel Control Room (Andon), con un "
        "motivo{names}.",
        "release_names": ": {names}",
        "completed": "Fatto: {decisions} decisioni ai gate, costo del modello {cost}.",
        "completed_next": "Poi: controlla la catena di audit (Registro di audit) o confronta "
        "questa esecuzione con un'altra (Confronto).",
        "failed_check": "Un controllo deterministico ha fermato l'esecuzione anche se le "
        "persone avevano approvato: una rete di sicurezza che non dipende dalle persone.",
        "failed_agent": "Una stazione IA è fallita; nulla dopo di lei è stato eseguito.",
        "failed_bad_answer": "La stazione IA `{station}` ha risposto, ma non nella forma che "
        "questa linea richiede. Le è stato chiesto di correggere la risposta e anche la correzione "
        "è stata rifiutata, quindi il motore ha fermato l'esecuzione invece di tirare a "
        "indovinare. Dopo `{station}` non è stato eseguito nulla e non è stato pubblicato nulla.",
        "failed_model_call": "La stazione IA `{station}` non ha avuto risposta dal modello: la "
        "chiamata al fornitore è fallita (rete, chiave, limite di richieste o un disservizio). "
        "Dopo di lei non è stato eseguito nulla e non è stato pubblicato nulla.",
        "failed_provider_cap": "Il tetto di spesa del fornitore ha rifiutato una chiamata di "
        "`{station}`, quindi non si è speso altro. Dopo di lei non è stato eseguito nulla e non è "
        "stato pubblicato nulla.",
        "failed_agent_named": "La stazione IA `{station}` si è fermata con un errore. Dopo di lei "
        "non è stato eseguito nulla e non è stato pubblicato nulla.",
        "failed_tool_named": "Il passo `{station}` (senza IA) ha rifiutato di andare avanti. Dopo "
        "di lui non è stato eseguito nulla e non è stato pubblicato nulla.",
        "failed_next": "E adesso: l'esecuzione non può riprendere. Per riprovare, {names} può "
        "avviare una nuova esecuzione (con un modello reale si paga di nuovo). Se torna lo stesso "
        "errore, la linea va corretta: passa all'architetto il dettaglio tecnico.",
        "failed_next_anyone": "E adesso: l'esecuzione non può riprendere. Per riprovare, avvia "
        "una nuova esecuzione (con un modello reale si paga di nuovo). Se torna lo stesso errore, "
        "la linea va corretta: passa all'architetto il dettaglio tecnico.",
        "running_wait": "Adesso nessuno deve fare nulla: aspetta, la pagina si aggiorna da sola.",
        "failed_other": "L'esecuzione si è fermata: {why}.",
        "rejected": "Una persona ha rifiutato il lavoro a `{gate}` e l'esecuzione è finita. "
        "Non è stato pubblicato nulla.",
        "sim_decided": "{person} (persona simulata) ha {verb} a `{gate}`{note}. Il motore ha "
        "controllato {person} come se avesse cliccato; il record dice che la persona era "
        "simulata.",
        "sim_someone": "una persona della demo",
        "sim_unmatched": "Il modello simulato ha solo risposte scritte in anticipo, e questa nota "
        "non corrisponde a quella che si aspetta. Ricomincia e usa la nota suggerita al gate "
        "(dice cosa aspetta il copione). Con un modello reale va bene qualsiasi nota.",
        "sim_approve": "approvato",
        "sim_reject": "respinto",
        "sim_edit": "modificato",
        "ended": "L'esecuzione è finita: {why}.",
        "interrupted": "Il server si è fermato mentre l'esecuzione era attiva, quindi non può "
        "continuare. Avviane una nuova.",
        "unreadable": "La catena di audit di questa esecuzione non si verifica: un record è "
        "stato cambiato o tolto. Non viene mostrato nulla.",
        "model_sim": "Modello simulato: nessuna chiave, nessun costo. Le persone che decidono "
        "sono reali.",
        "model_sim_mixed": "Modello simulato: nessuna chiave, nessun costo. Hanno deciso persone "
        "reali, tranne le decisioni segnate come persona simulata.",
        "model_live": "Modello reale ({provider}): ogni chiamata si paga ed è limitata dal budget.",
        "rehearsal": "Prova completa: modello e persone sono simulati.",
        "tip_andon": "L'Andon ferma tutte le esecuzioni insieme. Entra come "
        "manager e provalo nel Control Room (Andon), poi rilascialo.",
        "tip_compare": "Avvia una seconda esecuzione, decidi in modo diverso e confronta le due.",
        "not_published": "Non pubblicato: il controllo `{check}` ha trovato {problems}. "
        "Approvare senza correggerli non supera il controllo deterministico.",
        "rubber_lesson": "È la lezione del timbro di gomma: le persone hanno approvato, ma il "
        "controllo non dipende dalle persone. Ricomincia, rispondi alle domande e correggi il "
        "lavoro ai gate (modifica), poi approva.",
        "check_warn": "Prima di approvare: il report `{check}` mostra {n} problema/i: "
        "{problems}. Se approvi, `{next}` rifiuterà e non verrà pubblicato nulla (la lezione "
        "del timbro di gomma). Respingi con una nota, oppure torna indietro e correggi.",
    },
}

ROLE_WORD = {
    "en": {"architect": "architect", "validator": "validator", "manager": "manager"},
    "it": {"architect": "architetto", "validator": "validatore", "manager": "manager"},
}
OR_WORD = {"en": " or ", "it": " o "}


def _lang(lang: str) -> str:
    return lang if lang in LANGS else "en"


def _t(lang: str, key: str, **values: Any) -> str:
    return COACH[_lang(lang)][key].format(**values)


def _people(names: Sequence[Principal], lang: str) -> str:
    words = [
        f"{p.id} ({ROLE_WORD[_lang(lang)].get(p.role.value if p.role else '', '?')})" for p in names
    ]
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + OR_WORD[_lang(lang)] + words[-1]


def _age(seconds: float, lang: str) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "meno di un minuto" if lang == "it" else "less than a minute"
    if minutes < 120:
        return f"{minutes} min"
    return f"{minutes // 60} h"


def _humans(directory: Mapping[str, Principal]) -> list[Principal]:
    return sorted(
        (p for p in directory.values() if p.kind is PrincipalKind.HUMAN and p.role is not None),
        key=lambda p: p.id,
    )


# ------------------------------------------------------------- check reports
# A deterministic check reports its result as data. Two shapes are read, by convention, from
# any pack: {"passed": false, "problems": [{"code", "detail"}, ...]} (optionally under
# "report"), and {"verdict": "fail", "checks": [{"id", "passed", "detail"}, ...]}. Only counts
# per code leave this module: never the details.
CHECK_WORDS: dict[str, dict[str, tuple[str, str]]] = {
    "en": {
        "open_question": ("unanswered question", "unanswered questions"),
        "uncovered_requirement": (
            "requirement without a criterion",
            "requirements without a criterion",
        ),
        "open_marker": ("TODO left in the text", "TODOs left in the text"),
        "duplicate_requirement": ("duplicated requirement", "duplicated requirements"),
        "duplicate_criterion": ("duplicated criterion", "duplicated criteria"),
        "orphan_criterion": (
            "criterion naming a missing requirement",
            "criteria naming a missing requirement",
        ),
    },
    "it": {
        "open_question": ("domanda senza risposta", "domande senza risposta"),
        "uncovered_requirement": (
            "requisito senza criterio",
            "requisiti senza criterio",
        ),
        "open_marker": ("TODO rimasto nel testo", "TODO rimasti nel testo"),
        "duplicate_requirement": ("requisito duplicato", "requisiti duplicati"),
        "duplicate_criterion": ("criterio duplicato", "criteri duplicati"),
        "orphan_criterion": (
            "criterio che nomina un requisito inesistente",
            "criteri che nominano un requisito inesistente",
        ),
    },
}
_CODE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,40}$")
_FROM_ERROR = re.compile(r"(\d+) ([a-z][a-z ]{0,40}?) \(e\.g\.")


def failing_check(payload: object) -> dict[str, int] | None:
    """Problem counts per code if `payload` is a failing check report, else None."""
    if not isinstance(payload, dict):
        return None
    inner = payload.get("report")
    report: dict[str, Any] = inner if isinstance(inner, dict) else payload
    rows: list[Any]
    if report.get("passed") is False and isinstance(report.get("problems"), list):
        rows = [p.get("code") if isinstance(p, dict) else None for p in report["problems"]]
    elif report.get("verdict") == "fail" and isinstance(report.get("checks"), list):
        rows = [
            c.get("kind") or c.get("id")
            for c in report["checks"]
            if isinstance(c, dict) and c.get("passed") is False
        ]
    else:
        return None
    counts: dict[str, int] = {}
    for raw in rows:
        code = raw if isinstance(raw, str) and _CODE.match(raw) else "problem"
        counts[code] = counts.get(code, 0) + 1
    return counts or {"problem": 1}


def counts_from_error(error: str | None) -> dict[str, int] | None:
    """Problem counts from a check's refusal text ("4 open question (e.g. ...); ...")."""
    if not error:
        return None
    counts: dict[str, int] = {}
    for n, words in _FROM_ERROR.findall(error):
        code = words.strip().replace(" ", "_")
        counts[code] = counts.get(code, 0) + int(n)
    return counts or None


def problems_phrase(counts: Mapping[str, int], lang: str) -> str:
    """ "4 unanswered questions, 1 requirement without a criterion and 2 TODOs"."""
    lang = _lang(lang)
    words = CHECK_WORDS[lang]
    parts = []
    for code, n in counts.items():
        one, many = words.get(code, (code.replace("_", " "), code.replace("_", " ")))
        parts.append(f"{n} {one if n == 1 else many}")
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + OR_AND[lang] + parts[-1]


OR_AND = {"en": " and ", "it": " e "}


@dataclass
class CoachInput:
    """What the coach reads: the story, the line's separation-of-duties flag, the configured
    people, who is looking, who edited the work under review, and the global Andon."""

    story: RunStory
    sod: bool
    directory: Mapping[str, Principal]
    viewer: Principal
    editors: frozenset[str] = frozenset()
    global_andon: bool = False
    andon_tried: bool = False
    use_case: UseCase | None = None
    age_seconds: float | None = None
    # Failing check reports among the current artifacts, as counts per code (only read for a
    # viewer who may read payloads), and the last station failure's own text.
    checks: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    failed_error: str | None = None
    # The failure's exception class name (`station.failed.error_type`): structure, not free
    # text, so it picks the plain-language reason for every reader.
    failed_type: str | None = None


# Exception class names (`station.failed.error_type`) and the plain reason each one gets.
BAD_ANSWER = frozenset(
    {"StructuredOutputError", "MalformedModelOutput", "ValidationError", "JSONDecodeError"}
)
PROVIDER_CAP = frozenset({"ModelBudgetExceeded"})
MODEL_CALL = frozenset({"ModelCallError"})
# Steps of the panel that need the viewer: the page opens it by itself on these.
ATTENTION = frozenset(
    {
        "gate_you",
        "gate_other",
        "gate_nobody",
        "stopped",
        "global_andon",
        "completed",
        "failed",
        "rejected",
        "ended",
        "interrupted",
        "unreadable",
    }
)


def deciders(inp: CoachInput) -> list[Principal]:
    """The people the engine would let decide the pending gate (engine.decide's rules)."""
    starter = inp.story.run.triggered_by
    return [
        p
        for p in _humans(inp.directory)
        if p.has(Permission.DECIDE_GATE)
        and not (inp.sod and p.id == starter)
        and p.id not in inp.editors
    ]


def _station(story: RunStory, sid: str | None) -> StationState | None:
    for st in story.stations:
        if st.id == sid:
            return st
    return None


def _after_gate(story: RunStory, gate: str) -> StationState | None:
    """The first station after `gate` (before the next gate) that writes or acts outside."""
    seen = False
    for st in story.stations:
        if st.id == gate:
            seen = True
            continue
        if seen and st.kind == "gate":
            return None
        if seen and st.side_effect in ("write", "external"):
            return st
    return None


def _failure_reason(inp: CoachInput, st: StationState | None, lang: str) -> str:
    """A station's failure in plain words, from its kind and the exception's class name."""
    if st is None:
        return _t(lang, "failed_other", why=inp.story.run.end_reason or "?")
    kind = inp.failed_type or ""
    if st.kind == "tool":
        return _t(lang, "failed_tool_named", station=st.id)
    if kind in BAD_ANSWER:
        return _t(lang, "failed_bad_answer", station=st.id)
    if kind in PROVIDER_CAP:
        return _t(lang, "failed_provider_cap", station=st.id)
    if kind in MODEL_CALL:
        return _t(lang, "failed_model_call", station=st.id)
    return _t(lang, "failed_agent_named", station=st.id)


def _who_acts(inp: CoachInput, names_visible: bool) -> tuple[str, str | None, list[Principal]]:
    """The panel's step, whose move it is, and who may act."""
    story, run = inp.story, inp.story.run
    status = run.status
    if status == "unreadable":
        return "unreadable", None, []
    if inp.global_andon and status not in ("completed", "failed", "rejected", "ended"):
        able = [p for p in _humans(inp.directory) if p.has(Permission.RELEASE_ANDON)]
        mine = any(p.id == inp.viewer.id for p in able)
        return "global_andon", "you" if mine else ("others" if able else "nobody"), able
    if status == "awaiting_gate" and story.current is not None:
        who = deciders(inp)
        viewer = inp.viewer
        if any(p.id == viewer.id for p in who):
            return "gate_you", "you", who
        if not who:
            return "gate_nobody", "nobody", []
        started = inp.sod and viewer.id == run.triggered_by
        if names_visible and (started or viewer.id in inp.editors):
            return "gate_other", "others", who
        return "gate_watch", "others", who
    if status == "running":
        return "running", "machine", []
    if status == "stopped":
        able = [p for p in _humans(inp.directory) if p.has(Permission.RELEASE_ANDON)]
        mine = any(p.id == inp.viewer.id for p in able)
        return "stopped", "you" if mine else ("others" if able else "nobody"), able
    if status in ("completed", "failed", "rejected", "ended", "interrupted"):
        return status, None, []
    return status or "", None, []


def coach(inp: CoachInput, lang: str = "en") -> Coach:
    """What is happening now, what to do next, and tips, for one run and one viewer."""
    lang = _lang(lang)
    story, run = inp.story, inp.story.run
    names_visible = inp.viewer.kind is PrincipalKind.HUMAN and inp.viewer.role is not None
    items: list[CoachItem] = []
    reason: str | None = None
    failed_station: str | None = None
    warning: list[str] = []  # the gate's check warning, if any (one)

    def add(kind: str, key: str, concept: str | None = None, **values: Any) -> None:
        items.append(CoachItem(kind=kind, text=_t(lang, key, **values), concept=concept))

    status = run.status
    current = _station(story, story.current)
    if status == "unreadable":
        add("warn", "unreadable", "audit")
    elif inp.global_andon and status not in ("completed", "failed", "rejected", "ended"):
        add("now", "global_andon", "andon")
        _release(inp, lang, add, names_visible)
    elif status == "awaiting_gate" and current is not None:
        text = _check_warning(inp, current, lang)
        if text is not None:
            warning.append(text)
            items.append(CoachItem(kind="warn", text=text, concept="gate"))
        _waiting(inp, current, lang, add, names_visible)
    elif status == "running":
        if current is None:
            add("now", "starting")
        elif current.kind == "agent":
            add("now", "running_agent", "agent", station=current.id)
        elif current.kind == "inspector":
            add("now", "running_inspector", "inspector", station=current.id)
        elif current.side_effect in ("write", "external"):
            add("now", "running_tool_write", "side_effect", station=current.id)
        else:
            add("now", "running_tool", "tool", station=current.id)
        add("next", "running_wait")
    elif status == "stopped":
        andon = run.andon
        if andon is not None and andon.automatic and "budget" in andon.reason:
            add("now", "stopped_budget", "budget")
        else:
            reason = andon.reason if andon is not None and names_visible else ""
            add(
                "now",
                "stopped_andon",
                "andon",
                reason=_t(lang, "stopped_reason", reason=reason) if reason else "",
            )
        _release(inp, lang, add, names_visible)
    elif status == "completed":
        decisions = sum(1 for g in story.gates for r in g.rounds if r.decision)
        add("now", "completed", decisions=decisions, cost=money(run.cost_usd, lang))
        add("next", "completed_next", "audit")
    elif status == "failed":
        st = current
        failed_station = st.id if st is not None else None
        found = _failed_check(inp, st)
        if st is not None and st.kind == "tool" and found is not None:
            check, counts = found
            reason = _t(lang, "not_published", check=check, problems=problems_phrase(counts, lang))
            items.append(CoachItem(kind="now", text=reason, concept="tool"))
            approved = any(r.decision == "approve" for g in story.gates for r in g.rounds)
            if approved:
                add("why", "rubber_lesson", "gate")
        elif "has no entry matching the prompt" in (inp.failed_error or ""):
            # SimulationError: a scripted model got a note it has no answer for (ADR 0003)
            reason = _t(lang, "sim_unmatched")
            items.append(CoachItem(kind="now", text=reason, concept="provenance"))
        else:
            # Any other failure: said in plain words from the station's kind and the
            # exception's class; the station's own text goes in `reason_raw` (people only).
            reason = _failure_reason(inp, st, lang)
            concept = "tool" if st is not None and st.kind == "tool" else "agent"
            items.append(CoachItem(kind="now", text=reason, concept=concept))
            approved = any(r.decision == "approve" for g in story.gates for r in g.rounds)
            if st is not None and st.kind == "tool" and approved:
                add("why", "failed_check", "tool")
        starters = [
            p
            for p in _humans(inp.directory)
            if run.model_simulated or p.has(Permission.START_LIVE_RUN)
        ]
        if names_visible and starters:
            add("next", "failed_next", "roles", names=_people(starters, lang))
        else:
            add("next", "failed_next_anyone", "roles")
        add("tip", "tip_compare")
    elif status in ("rejected", "ended"):
        gate = next(
            (g.gate for g in reversed(story.gates) for r in g.rounds if r.decision == "reject"),
            None,
        )
        if gate is not None:
            add("now", "rejected", "gate", gate=gate)
        else:
            add("now", "ended", why=run.end_reason or "?")
        add("tip", "tip_compare")
    elif status == "interrupted":
        add("warn", "interrupted")

    # The latest decision, if a simulated demo person took it (ADR 0020): say who and what.
    decided = [(r.decided_at or "", g.gate, r) for g in story.gates for r in g.rounds if r.decision]
    if decided:
        _, gate_id, last = max(decided, key=lambda x: x[0])
        if last.simulated:
            add(
                "why",
                "sim_decided",
                "gate",
                person=last.by if names_visible and last.by else _t(lang, "sim_someone"),
                verb=_t(lang, f"sim_{last.decision}")
                if last.decision in ("approve", "reject", "edit")
                else last.decision,
                gate=gate_id,
                note=f": {last.note.rstrip('.')}" if last.note else "",
            )

    if inp.use_case is not None and status not in ("unreadable",):
        hint = inp.use_case.hint(lang, story.current)
        if hint:
            items.append(CoachItem(kind="pack", text=hint, concept=None))
    if status in ("running", "awaiting_gate") and not inp.andon_tried and not inp.global_andon:
        add("tip", "tip_andon", "andon")
    if status != "unreadable":
        if run.model_simulated and run.people_simulated:
            add("why", "rehearsal", "provenance")
        elif run.model_simulated:
            mixed = any(r.simulated for g in story.gates for r in g.rounds)
            add("why", "model_sim_mixed" if mixed else "model_sim", "provenance")
        else:
            add("why", "model_live", "provenance", provider=run.model_provider or "?")
    step, actor, able = _who_acts(inp, names_visible)
    return Coach(
        run_id=run.id,
        status=status,
        line=run.line,
        current=story.current,
        version=f"{story.version}:{int(inp.global_andon)}:{int(inp.andon_tried)}",
        items=items,
        reason=reason,
        reason_raw=inp.failed_error if names_visible and reason else None,
        check_warning=warning[0] if warning else None,
        step=step,
        attention=step in ATTENTION,
        actor=actor,
        actors=[_people([p], lang) for p in able] if names_visible else [],
        failed_station=failed_station,
    )


def _waiting(inp: CoachInput, gate: StationState, lang: str, add: Any, names_visible: bool) -> None:
    story = inp.story
    work = ", ".join(f"`{s}`" for s in gate.reviews) or "?"
    add("now", "waiting", "gate", gate=gate.id, work=work)
    if inp.age_seconds is not None and inp.age_seconds >= 60:
        add("now", "waiting_age", age=_age(inp.age_seconds, lang))
    who = deciders(inp)
    viewer = inp.viewer
    if names_visible:
        starter = story.run.triggered_by
        if inp.sod and viewer.id == starter and viewer.has(Permission.DECIDE_GATE):
            if who:
                add("next", "you_sod", "sod", names=_people(who, lang))
            else:
                add("next", "you_sod_nobody", "sod")
        elif viewer.id in inp.editors:
            add("next", "you_edited", "sod")
        elif any(p.id == viewer.id for p in who):
            add("next", "you_can", "gate", gate=gate.id)
        else:
            add("next", "you_watch", "roles")
            if who:
                add("next", "who", "roles", names=_people(who, lang))
                add("tip", "private_window", "personas")
        if not who and not (inp.sod and viewer.id == starter):
            add("warn", "who_nobody", "roles")
        refusals: list[str] = next(
            (g.rounds[-1].refusals for g in story.gates if g.gate == gate.id and g.rounds), []
        )
        if refusals:
            add("why", "refused", "sod", names=", ".join(refusals))
    if gate.on_reject in (None, "end"):
        add("tip", "tip_reject_end", "rework")
    else:
        rounds = next((g.rounds for g in story.gates if g.gate == gate.id), [])
        used = sum(1 for r in rounds if r.decision == "reject")
        top = gate.max_retries if gate.max_retries is not None else 0
        if used < top:
            add("tip", "tip_reject", "rework", left=top - used, max=top)
        else:
            add("tip", "tip_reject_last", "rework")
    reviewed = [_station(story, s) for s in gate.reviews]
    if any(s is not None and s.kind == "agent" for s in reviewed):
        add("tip", "tip_edit", "sod")
    effect = _after_gate(story, gate.id)
    if effect is not None:
        add(
            "why",
            "after_gate",
            "side_effect",
            station=effect.id,
            effect=_t(lang, f"effect_{effect.side_effect}"),
        )


def _failed_check(inp: CoachInput, st: StationState | None) -> tuple[str, Mapping[str, int]] | None:
    """The check that made a tool station refuse: a failing report among its inputs, or
    the counts its own refusal names."""
    if st is None:
        return None
    for sid in st.inputs:
        if sid in inp.checks:
            return sid, inp.checks[sid]
    counts = counts_from_error(inp.failed_error)
    return (st.id, counts) if counts else None


def _check_warning(inp: CoachInput, gate: StationState, lang: str) -> str | None:
    """At a gate whose work under review is a failing check report: say, before anyone
    approves, that the step reading it will refuse."""
    for sid in gate.reviews:
        counts = inp.checks.get(sid)
        if not counts:
            continue
        after = [
            s
            for s in inp.story.stations
            if sid in s.inputs and s.kind == "tool" and s.side_effect in ("write", "external")
        ]
        if not after:
            # Nothing that writes reads this report (an advisory inspector, say): no claim
            # that a later step will refuse.
            continue
        return _t(
            lang,
            "check_warn",
            check=sid,
            n=sum(counts.values()),
            problems=problems_phrase(counts, lang),
            next=after[0].id,
        )
    return None


def _release(inp: CoachInput, lang: str, add: Any, names_visible: bool) -> None:
    names = ""
    if names_visible:
        able = [p for p in _humans(inp.directory) if p.has(Permission.RELEASE_ANDON)]
        if able:
            names = _t(lang, "release_names", names=_people(able, lang))
    add("next", "release", "andon", names=names)


# ===================================================================== scenarios
SCENARIO_TEXT: dict[str, dict[str, str]] = {
    "en": {
        "happy": "Happy path",
        "happy_about": "Start a run and approve each gate: the line runs to the end and "
        "everything is recorded.",
        "plan": "Who does what: start the run as {starters}; then open the Control Room in "
        "a private window and decide as {deciders}. The person who starts a run cannot "
        "approve it: if {someone} starts, {others} decides.",
        "alone": "Alone at the keyboard: a simulated second person decides",
        "alone_about": 'Demo mode only. Start a run yourself; at each gate press "Let vera '
        'decide (simulated)" and pick how she decides: careful, rubber stamp, or reject with a '
        "note. The engine decides as that person, with every check: you still cannot decide "
        "your own run, and the record says the person was simulated.",
        "alone_start": "Start a run of a line (Control Room, Runs).",
        "alone_sim": "At a gate, let a demo person decide (simulated).",
        "alone_other": "The simulated person is not the one who started the run (the engine "
        "checks it).",
        "alone_end": "The run ends, with each simulated decision marked in the audit chain.",
        "rubber": "The validator rubber-stamps: the check still stops it",
        "rubber_about": 'Approve every gate of the spec line with a note like "ok", without '
        "answering the questions: people approve, the deterministic check still refuses.",
        "rubber_start": "Start a run of the spec line (change_request_spec).",
        "rubber_approve": "Approve every gate without fixing the work (no rejection, no edit).",
        "rubber_stopped": "The check stops it: the run fails and nothing is published.",
        "happy_start": "Start a run of a line (Control Room, Runs).",
        "happy_first": "Approve the first gate as a validator.",
        "happy_end": "Approve every gate until the run completes.",
        "happy_verify": "The audit chain of the run verifies (Audit log).",
        "rework": "Reject and rework",
        "rework_about": "Send work back with a note and watch the agent redo it.",
        "rework_start": "Start a run of a line.",
        "rework_reject": "At a gate, reject with a note that says what is wrong.",
        "rework_redo": "The agent runs again with your note.",
        "rework_approve": "Approve the revised work at the same gate.",
        "rework_end": "The run completes.",
        "sod": "Separation of duties",
        "sod_about": "The person who starts a run cannot approve it, even with the right role.",
        "sod_start": "Start a run as a person who may decide gates (anna, architect).",
        "sod_refused": "Open the gate as the same person: the buttons are off and the page "
        "says why. (An attempt through the API is refused and recorded.)",
        "sod_other": "A different person (vera) decides the gate.",
        "andon": "Andon and budget stop",
        "andon_about": "Stop the line with the Andon and release it; with a real model the "
        "budget pulls it by itself.",
        "andon_start": "Start a run of a line.",
        "andon_pull": "As a manager (marco), pull the Andon on the run or for every run.",
        "andon_release": "Release it with a reason.",
        "andon_resume": "The run goes on after the release.",
        "andon_budget": "Optional, real model: the budget stop pulls the Andon before spending.",
        "tamper": "Tampered audit detected",
        "tamper_about": "Change one record in a COPY of a demo database and watch the "
        "verification fail. Offline: the Control Room's database is never touched.",
        "tamper_run": "Run a demo on the command line: magister demo data --out demo\\careful",
        "tamper_copy": "Make a tampered copy: python deploy\\magister_tamper_demo.py "
        "demo\\careful\\audit.db demo\\tampered.db",
        "tamper_ok": "The original verifies: magister audit verify --db demo\\careful\\audit.db",
        "tamper_fail": "The copy fails: magister audit verify --db demo\\tampered.db",
        "manual": "Tick it yourself: this happens outside the Control Room.",
    },
    "it": {
        "happy": "Percorso felice",
        "happy_about": "Avvia un'esecuzione e approva ogni gate: la linea arriva in fondo e "
        "tutto viene registrato.",
        "plan": "Chi fa cosa: avvia l'esecuzione come {starters}; poi apri il Control Room "
        "in una finestra privata e decidi come {deciders}. Chi avvia un'esecuzione non può "
        "approvarla: se avvia {someone}, decide {others}.",
        "alone": "Da solo alla tastiera: decide una seconda persona simulata",
        "alone_about": "Solo in modalità demo. Avvia tu un'esecuzione; a ogni gate premi \"Fai "
        'decidere vera (persona simulata)" e scegli come decide: attenta, timbro, o respingi '
        "con una nota. Il motore decide come quella persona, con ogni controllo: tu non puoi "
        "comunque decidere la tua esecuzione, e il record dice che la persona era simulata.",
        "alone_start": "Avvia un'esecuzione di una linea (Control Room, Esecuzioni).",
        "alone_sim": "A un gate, fai decidere una persona della demo (simulata).",
        "alone_other": "La persona simulata non è chi ha avviato l'esecuzione (lo controlla il "
        "motore).",
        "alone_end": "L'esecuzione finisce, con ogni decisione simulata segnata nella catena di "
        "audit.",
        "rubber": "Il validatore mette il timbro: il controllo lo ferma lo stesso",
        "rubber_about": 'Approva ogni gate della linea spec con una nota come "ok", senza '
        "rispondere alle domande: le persone approvano, il controllo deterministico rifiuta "
        "lo stesso.",
        "rubber_start": "Avvia un'esecuzione della linea spec (change_request_spec).",
        "rubber_approve": "Approva ogni gate senza correggere il lavoro (nessun rifiuto, "
        "nessuna modifica).",
        "rubber_stopped": "Il controllo la ferma: l'esecuzione fallisce e non si pubblica nulla.",
        "happy_start": "Avvia un'esecuzione di una linea (Control Room, Esecuzioni).",
        "happy_first": "Approva il primo gate come validatore.",
        "happy_end": "Approva ogni gate finché l'esecuzione si completa.",
        "happy_verify": "La catena di audit dell'esecuzione si verifica (Registro di audit).",
        "rework": "Rifiuto e rilavorazione",
        "rework_about": "Rimanda indietro il lavoro con una nota e guarda l'agente rifarlo.",
        "rework_start": "Avvia un'esecuzione di una linea.",
        "rework_reject": "A un gate, rifiuta con una nota che dice cosa non va.",
        "rework_redo": "L'agente lavora di nuovo con la tua nota.",
        "rework_approve": "Approva il lavoro rivisto allo stesso gate.",
        "rework_end": "L'esecuzione si completa.",
        "sod": "Separazione dei compiti",
        "sod_about": "Chi avvia un'esecuzione non può approvarla, anche con il ruolo giusto.",
        "sod_start": "Avvia un'esecuzione come una persona che può decidere ai gate (anna, "
        "architetto).",
        "sod_refused": "Apri il gate come la stessa persona: i pulsanti sono spenti e la "
        "pagina dice perché. (Un tentativo dall'API viene rifiutato e registrato.)",
        "sod_other": "Una persona diversa (vera) decide il gate.",
        "andon": "Andon e stop di budget",
        "andon_about": "Ferma la linea con l'Andon e rilasciala; con un modello reale lo tira "
        "da solo il budget.",
        "andon_start": "Avvia un'esecuzione di una linea.",
        "andon_pull": "Come manager (marco), tira l'Andon sull'esecuzione o su tutte.",
        "andon_release": "Rilascialo con un motivo.",
        "andon_resume": "L'esecuzione riprende dopo il rilascio.",
        "andon_budget": "Facoltativo, modello reale: lo stop di budget tira l'Andon prima di "
        "spendere.",
        "tamper": "Audit manomesso scoperto",
        "tamper_about": "Cambia un record in una COPIA di un database della demo e guarda la "
        "verifica fallire. Offline: il database del Control Room non viene mai toccato.",
        "tamper_run": "Esegui una demo da riga di comando: magister demo data --out demo\\careful",
        "tamper_copy": "Crea una copia manomessa: python deploy\\magister_tamper_demo.py "
        "demo\\careful\\audit.db demo\\tampered.db",
        "tamper_ok": "L'originale si verifica: magister audit verify --db demo\\careful\\audit.db",
        "tamper_fail": "La copia fallisce: magister audit verify --db demo\\tampered.db",
        "manual": "Spuntalo tu: succede fuori dal Control Room.",
    },
}
SCENARIOS = ("alone", "happy", "rework", "sod", "rubber", "andon", "tamper")


def _data(r: AuditRecord) -> Mapping[str, Any]:
    return r.data if isinstance(r.data, dict) else {}


def _first(records: Sequence[AuditRecord], pred: Any, after: int = -1) -> AuditRecord | None:
    for r in records:
        if r.seq > after and pred(r):
            return r
    return None


def _plan(directory: Mapping[str, Principal], lang: str) -> str | None:
    """ "Start as X, decide as Y": the configured people, managers first as starters (they
    cannot decide, so nobody is tempted), validators as deciders."""
    people = _humans(directory)
    order = {"manager": 0, "architect": 1}
    starters = sorted(
        (p for p in people if p.role is not None and p.role.value in order),
        key=lambda p: (order[p.role.value if p.role else ""], p.id),
    )
    deciders = [p for p in people if p.role is not None and p.role.value == "validator"]
    if not starters or not deciders:
        return None
    someone = deciders[-1]
    others = [p for p in people if p.has(Permission.DECIDE_GATE) and p.id != someone.id]
    return SCENARIO_TEXT[lang]["plan"].format(
        starters=_people(starters, lang),
        deciders=_people(deciders, lang),
        someone=someone.id,
        others=_people(others, lang) if others else "?",
    )


def scenario_progress(
    records: Sequence[AuditRecord],
    *,
    status: str | None,
    verified: bool,
    directory: Mapping[str, Principal],
    lang: str = "en",
    run_id: str | None = None,
) -> list[Scenario]:
    """Each scenario's checklist for one run, ticked from its audit records. With no run
    (`records` empty) nothing is ticked."""
    lang = _lang(lang)
    tx = SCENARIO_TEXT[lang]
    started = _first(records, lambda r: r.type == "run.started")
    starter = started.actor if started is not None else None
    decided = [r for r in records if r.type == "gate.decided"]
    approves = [r for r in decided if _data(r).get("decision") == "approve"]
    rejects = [r for r in decided if _data(r).get("decision") == "reject"]

    def step(sid: str, done: bool, auto: bool = True) -> ScenarioStep:
        return ScenarioStep(
            id=sid, text=tx[sid], done=done, auto=auto, hint=None if auto else tx["manual"]
        )

    # happy path
    happy = [
        step("happy_start", started is not None),
        step("happy_first", bool(approves)),
        step("happy_end", status == "completed"),
        step("happy_verify", status == "completed" and verified),
    ]
    # reject and rework
    reject = rejects[0] if rejects else None
    redo = (
        _first(records, lambda r: r.type == "station.started", after=reject.seq)
        if reject is not None
        else None
    )
    again = (
        _first(
            records,
            lambda r: (
                r.type == "gate.decided"
                and _data(r).get("decision") == "approve"
                and _data(r).get("gate") == _data(reject).get("gate")
            ),
            after=reject.seq,
        )
        if reject is not None
        else None
    )
    rework = [
        step("rework_start", started is not None),
        step("rework_reject", reject is not None),
        step("rework_redo", redo is not None),
        step("rework_approve", again is not None),
        step("rework_end", again is not None and status == "completed"),
    ]
    # separation of duties
    who = directory.get(starter or "")
    can_decide = who is not None and who.has(Permission.DECIDE_GATE)
    refused = _first(records, lambda r: r.type == "gate.decision_denied" and r.actor == starter)
    other = _first(records, lambda r: r.type == "gate.decided" and r.actor != starter)
    sod = [
        step("sod_start", started is not None and can_decide),
        # The page keeps the starter's buttons off, so this ticks on a recorded refusal (an
        # API attempt) or once someone else has decided in their place.
        step("sod_refused", can_decide and (refused is not None or other is not None)),
        step("sod_other", can_decide and other is not None),
    ]
    # Andon
    pulled = _first(records, lambda r: r.type == "andon.pulled")
    released = (
        _first(records, lambda r: r.type == "andon.released", after=pulled.seq)
        if pulled is not None
        else None
    )
    resumed = (
        _first(
            records,
            lambda r: r.type in ("station.started", "gate.decided", "gate.requested"),
            after=released.seq,
        )
        if released is not None
        else None
    )
    budget = _first(
        records,
        lambda r: (
            r.type == "andon.pulled"
            and _data(r).get("automatic") is True
            and "budget" in str(_data(r).get("reason", ""))
        ),
    )
    andon = [
        step("andon_start", started is not None),
        step("andon_pull", pulled is not None),
        step("andon_release", released is not None),
        step("andon_resume", resumed is not None),
        step("andon_budget", budget is not None),
    ]
    # rubber stamp: approvals only, then a failed station after the last approval
    spec_line = started is not None and str(_data(started).get("line", "")).startswith(
        "change_request"
    )
    edited = any(r.type == "artifact.edited" for r in records)
    last_ok = approves[-1] if approves else None
    refused_after = (
        _first(records, lambda r: r.type == "station.failed", after=last_ok.seq)
        if last_ok is not None
        else None
    )
    stamped = bool(approves) and not rejects and not edited
    rubber = [
        step("rubber_start", spec_line),
        step("rubber_approve", spec_line and stamped),
        step(
            "rubber_stopped",
            spec_line and stamped and refused_after is not None and status == "failed",
        ),
    ]
    # alone at the keyboard: simulated people decide (demo mode)
    simulated = [r for r in decided if _data(r).get("simulated_person") is True]
    alone = [
        step("alone_start", started is not None),
        step("alone_sim", bool(simulated)),
        step("alone_other", bool(simulated) and all(r.actor != starter for r in simulated)),
        step(
            "alone_end",
            bool(simulated) and status in ("completed", "rejected", "failed"),
        ),
    ]
    tamper = [
        step(s, False, auto=False)
        for s in ("tamper_run", "tamper_copy", "tamper_ok", "tamper_fail")
    ]
    plan = _plan(directory, lang)
    out = []
    for sid, steps_ in (
        ("alone", alone),
        ("happy", happy),
        ("rework", rework),
        ("sod", sod),
        ("rubber", rubber),
        ("andon", andon),
        ("tamper", tamper),
    ):
        required = [s for s in steps_ if s.id != "andon_budget"]
        out.append(
            Scenario(
                id=sid,
                title=tx[sid],
                about=(
                    f"{tx[f'{sid}_about']} {plan}"
                    if plan and sid in ("happy", "rework")
                    else tx[f"{sid}_about"]
                ),
                steps=steps_,
                done=all(s.done for s in required) and all(s.auto for s in required),
                run_id=run_id,
            )
        )
    return out


__all__ = [
    "COACH",
    "SCENARIOS",
    "SCENARIO_TEXT",
    "CoachInput",
    "UseCase",
    "coach",
    "deciders",
    "discover_use_cases",
    "load_use_case_file",
    "parse_use_case",
    "scenario_progress",
    "use_case_for",
]
