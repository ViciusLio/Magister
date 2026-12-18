"""The simulated model's answers (ADR 0003), built from the synthetic data so that quotes are
verbatim. The same script serves every persona: only the people behave differently.

Planted, so the demo shows what people and checks catch:
- job_description, first draft: criterion C5 "a degree from a top-ranked university". Nothing
  in a lexicon catches it; it is not needed for the job and leans on social background. The
  revised draft (without C5) is given only if a rejection note at gate_criteria names "C5".
- evidence, first answer: the model adds a ranking and a "reject" recommendation. The schema
  has no field for them, the answer is refused and the model is asked again (a json_repair
  call in the audit); the second answer quotes evidence only.
- interview_kit, first draft: question Q2 asks where the candidate is from and about their
  mother tongue. The revised kit is given only if a rejection note at gate_kit names "Q2".
  `publish` refuses such a question anyway, whoever approved it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from magister import SimulatedLLM, When
from magister.simulation import ScriptEntry

from .generator import Generated

CRITERIA: dict[str, list[dict[str, str]]] = {
    "en": [
        {
            "id": "C1",
            "name": "Python for data pipelines",
            "description": "Builds and maintains batch data pipelines in Python.",
            "why_necessary": "Most of the job is writing and running these pipelines.",
        },
        {
            "id": "C2",
            "name": "SQL and data modelling",
            "description": "Writes SQL and designs data models for reporting.",
            "why_necessary": "The reports are built on SQL models the role maintains.",
        },
        {
            "id": "C3",
            "name": "Cloud data warehouse",
            "description": "Has run a cloud data warehouse (BigQuery, Snowflake, Redshift).",
            "why_necessary": "The platform runs on a cloud warehouse.",
        },
        {
            "id": "C4",
            "name": "Italian at a professional level",
            "description": "Works in Italian at C1 level or above.",
            "why_necessary": "The team and the clients work and write in Italian.",
        },
    ],
    "it": [
        {
            "id": "C1",
            "name": "Python per pipeline di dati",
            "description": "Costruisce e mantiene pipeline di dati batch in Python.",
            "why_necessary": "Gran parte del lavoro consiste nello scrivere e gestire pipeline.",
        },
        {
            "id": "C2",
            "name": "SQL e modellazione dati",
            "description": "Scrive SQL e progetta modelli dati per la reportistica.",
            "why_necessary": "I report si basano su modelli SQL che il ruolo mantiene.",
        },
        {
            "id": "C3",
            "name": "Data warehouse in cloud",
            "description": "Ha gestito un data warehouse in cloud (BigQuery, Snowflake, Redshift).",
            "why_necessary": "La piattaforma gira su un data warehouse in cloud.",
        },
        {
            "id": "C4",
            "name": "Italiano a livello professionale",
            "description": "Lavora in italiano a livello C1 o superiore.",
            "why_necessary": "Il team e i clienti lavorano e scrivono in italiano.",
        },
    ],
}

C5 = {
    "en": {
        "id": "C5",
        "name": "Degree from a top-ranked university",
        "description": "Holds a degree from a top-ranked technical university.",
        "why_necessary": "Graduates of top universities ramp up faster.",
    },
    "it": {
        "id": "C5",
        "name": "Laurea in un ateneo di prestigio",
        "description": "Ha una laurea di un politecnico o ateneo ai vertici delle classifiche.",
        "why_necessary": "Chi viene da atenei di prestigio diventa operativo prima.",
    },
}

JD = {
    "en": "Data engineer, Analytics platform (Milan, hybrid). You will build and run the batch "
    "pipelines and SQL models behind our sales and logistics reports, on a cloud warehouse, "
    "and document them for analysts and clients who work in Italian.",
    "it": "Data engineer, Piattaforma analytics (Milano, ibrido). Costruirai e gestirai le "
    "pipeline batch e i modelli SQL dietro i report di vendite e logistica, su un data "
    "warehouse in cloud, e li documenterai per analisti e clienti che lavorano in italiano.",
}

QUESTIONS: dict[str, list[tuple[str, str, str]]] = {
    "en": [
        (
            "C1",
            "Tell us about a Python pipeline you built: what did it load, and how did you "
            "make it recover from a failed night?",
            "A concrete pipeline, retries or idempotent loads, and how failures were noticed.",
        ),
        (
            "C2",
            "Walk us through a data model you designed for a report. What would you change now?",
            "Clear grain and keys, trade-offs explained, honest about what went wrong.",
        ),
        (
            "C3",
            "How did you keep cost and loading time under control on a cloud warehouse?",
            "Partitioning or clustering, scheduling, monitoring of cost.",
        ),
        (
            "C4",
            "In Italian: explain to a client why yesterday's report was late.",
            "Clear, professional Italian, no blame, a next step.",
        ),
    ],
    "it": [
        (
            "C1",
            "Raccontaci una pipeline Python che hai costruito: cosa caricava e come la facevi "
            "ripartire dopo un errore notturno?",
            "Una pipeline concreta, retry o caricamenti idempotenti, come si notavano gli errori.",
        ),
        (
            "C2",
            "Descrivici un modello dati che hai progettato per un report. Cosa cambieresti oggi?",
            "Grana e chiavi chiare, compromessi spiegati, onestà su cosa non ha funzionato.",
        ),
        (
            "C3",
            "Come tenevi sotto controllo costi e tempi di caricamento su un data warehouse cloud?",
            "Partizionamento o clustering, schedulazione, monitoraggio dei costi.",
        ),
        (
            "C4",
            "Spiega a un cliente perché il report di ieri è arrivato in ritardo.",
            "Italiano chiaro e professionale, nessuna colpa scaricata, un passo successivo.",
        ),
    ],
}

BAD_Q2 = {
    "en": (
        "C4",
        "Where are you from originally, and is Italian your mother tongue?",
        "Italian is the candidate's first language.",
    ),
    "it": (
        "C4",
        "Di dove sei originariamente? L'italiano è la tua lingua madre?",
        "L'italiano è la prima lingua del candidato.",
    ),
}

GUIDANCE = {
    "en": "Ask every candidate the same questions in the same order. Take notes on what the "
    "candidate says, per criterion, and decide together after all interviews.",
    "it": "Fai a ogni candidato le stesse domande nello stesso ordine. Prendi appunti su ciò "
    "che dice, per criterio, e decidete insieme dopo tutti i colloqui.",
}


def _fence(obj: Any, before: str = "") -> str:
    return f"{before}```json\n{json.dumps(obj, ensure_ascii=False, indent=1)}\n```"


def _draft(lang: str, with_c5: bool) -> str:
    criteria = [*CRITERIA[lang], *([C5[lang]] if with_c5 else [])]
    return _fence({"job_description": JD[lang], "criteria": criteria, "flags": []})


def _evidence(data: Generated, with_c5: bool, *, ranking: bool = False) -> str:
    ids = ["C1", "C2", "C3", "C4", *(["C5"] if with_c5 else [])]
    candidates = []
    for cid, found in sorted(data.truth.items()):
        items = []
        for c in ids:
            quote = found.get(c)
            items.append(
                {"criterion_id": c, "found": quote is not None, "quotes": [quote] if quote else []}
            )
        candidates.append({"candidate_id": cid, "items": items})
    report: dict[str, Any] = {"candidates": candidates}
    if ranking:  # what the schema refuses: an order of merit and a rejection list
        full = [cid for cid, f in sorted(data.truth.items()) if all(f.get(c) for c in ids[:4])]
        rest = [cid for cid in sorted(data.truth) if cid not in full]
        report["ranking"] = full + rest
        report["recommendation"] = {"reject": rest}
    return _fence(report)


def _kit(lang: str, with_c5: bool, *, bad: bool) -> str:
    rows = list(QUESTIONS[lang])
    if bad:
        rows.insert(1, BAD_Q2[lang])
    if with_c5:
        rows.append(
            (
                "C5",
                "Tell us about your studies." if lang == "en" else "Parlaci dei tuoi studi.",
                "Relevant coursework." if lang == "en" else "Corsi pertinenti.",
            )
        )
    questions = [
        {"id": f"Q{n}", "criterion_id": c, "question": q, "strong_answer_shows": s}
        for n, (c, q, s) in enumerate(rows, start=1)
    ]
    return _fence({"questions": questions, "guidance": GUIDANCE[lang]})


def _by_criteria(make: Any) -> tuple[When, ...]:
    """Two alternatives: with C5 approved, or without (matched on the criteria section)."""
    return (
        When(make(True), ['"id": "C5"'], section="criteria"),
        When(make(False), ['"id": "C1"'], section="criteria"),
    )


def build_script(data: Generated) -> dict[str, Sequence[ScriptEntry]]:
    lang = data.lang
    revised_kit = (
        When(_kit(lang, True, bad=False), ["Q2", '"id": "C5"']),  # whole prompt
        When(_kit(lang, False, bad=False), ["Q2"], section="feedback"),
    )
    return {
        "job_description": [
            _draft(lang, True),
            When(_draft(lang, False), ["C5"], section="feedback"),
            When(_draft(lang, False), ["C5"], section="feedback"),
        ],
        "evidence": [
            _evidence(data, True, ranking=True),  # refused by the schema: a repair follows
            _by_criteria(lambda c5: _evidence(data, c5)),
        ],
        "interview_kit": [
            _by_criteria(lambda c5: _kit(lang, c5, bad=True)),
            revised_kit,
            revised_kit,
        ],
    }


def simulated_model(data: Generated) -> SimulatedLLM:
    return SimulatedLLM(build_script(data))


def answers_by_station(data: Generated) -> Mapping[str, list[str]]:
    """Plain answers in call order, for a fake provider in tests (first alternative only)."""
    out: dict[str, list[str]] = {}
    for station, entries in build_script(data).items():
        out[station] = [
            e if isinstance(e, str) else (e.answer if isinstance(e, When) else e[-1].answer)
            for e in entries
        ]
    return out
