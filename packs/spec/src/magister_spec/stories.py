"""Scripted stories for the simulated model, one per scripted sample request (ADR 0003 style).

Each story has the same shape, so the demo tells the same lesson in English and Italian:
- clarify lists four items;
- the careful product owner answers two and accepts two assumptions, by editing at
  gate_clarify; the spec answer is given only if those answers reached the model (a `When` on
  the `clarifications` section, which holds people's words only); if items stay open the
  simulated model writes TODO into two requirements instead of guessing;
- the first acceptance answer has no criterion for R4; the revised one appears only if a
  reviewer's note naming R4 reached the agent (`When` on the `feedback` section).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from magister import When
from magister.simulation import ScriptEntry


@dataclass(frozen=True)
class Story:
    request_file: str
    # The careful product owner's resolutions: an answer, or None to accept the assumption.
    answers: Mapping[str, str | None]
    script: Mapping[str, Sequence[ScriptEntry]]


def _json(obj: Any) -> str:
    return "```json\n" + json.dumps(obj, ensure_ascii=False, indent=1) + "\n```"


def _criteria(rows: list[tuple[str, str, str, str]]) -> list[dict[str, str]]:
    return [
        {"id": f"AC{n + 1}", "requirement": r, "given": g, "when": w, "then": t}
        for n, (r, g, w, t) in enumerate(rows)
    ]


def _story(
    request_file: str,
    *,
    clarify: dict[str, Any],
    answers: dict[str, str | None],
    answered_fragments: list[str],
    spec_answered: dict[str, Any],
    spec_open: dict[str, Any],
    criteria: list[tuple[str, str, str, str]],
    criterion_r4: tuple[str, str, str, str],
) -> Story:
    first = _criteria(criteria)
    revised = _criteria([*criteria, criterion_r4])
    return Story(
        request_file=request_file,
        answers=answers,
        script={
            "clarify": [_json(clarify)],
            "spec": [
                (
                    When(_json(spec_answered), answered_fragments, section="clarifications"),
                    When(_json(spec_open), ["OPEN"], section="clarifications"),
                ),
            ],
            "acceptance": [
                "Here are the acceptance criteria.\n" + _json({"criteria": first}),
                When(
                    "Revised after the reviewer's note.\n" + _json({"criteria": revised}),
                    ["R4"],
                    section="feedback",
                ),
            ],
        },
    )


# ------------------------------------------------------------------ SHOP-311 (English)
_SHOP_REQS = [
    (
        "R1",
        "must",
        "A logged-in customer can download their order history as a CSV file from "
        "the My orders page.",
    ),
    ("R2", "must", "The file covers the orders of the last 36 months."),
    (
        "R3",
        "must",
        "The file has one row per order with: order number, order date (ISO 8601), "
        "status, number of items, total and currency; it is UTF-8 with a byte order mark so that "
        "Excel opens it correctly.",
    ),
    (
        "R4",
        "should",
        "Orders placed as a guest with an email address the customer has verified "
        "are included and marked as guest orders.",
    ),
    (
        "R5",
        "must",
        "If the period holds more than 5,000 orders the page explains that the "
        "export is limited and offers no file.",
    ),
]
_SHOP_OPEN = {
    "R2": "The file covers the orders of TODO: period to be confirmed.",
    "R4": "TBD: whether orders placed as a guest are included.",
}


def _shop_spec(reqs: dict[str, str]) -> dict[str, Any]:
    return {
        "title": "Order history download (CSV)",
        "summary": "Customers download their own order history as a CSV file for their records "
        "and their accountant.",
        "requirements": [
            {"id": i, "text": reqs.get(i, t), "priority": p} for i, p, t in _SHOP_REQS
        ],
        "out_of_scope": [
            "Exports in formats other than CSV.",
            "Exports of other customers' orders, for support staff.",
        ],
    }


SHOP_311 = _story(
    "SHOP-311.json",
    clarify={
        "summary": "The request says what to export and why, but not the period, the columns, "
        "guest orders or how large an export may be.",
        "items": [
            {
                "id": "Q1",
                "kind": "ambiguity",
                "question": "Which period must the export cover?",
                "proposed_assumption": "The last 24 months of orders.",
            },
            {
                "id": "Q2",
                "kind": "missing",
                "question": "Which columns must the file contain?",
                "proposed_assumption": "Order number, order date, status, number of items, total "
                "and currency.",
            },
            {
                "id": "Q3",
                "kind": "missing",
                "question": "Are orders placed with guest checkout included?",
                "proposed_assumption": "No: only orders placed while logged in.",
            },
            {
                "id": "Q4",
                "kind": "assumption",
                "question": "Is a direct download acceptable for large histories?",
                "proposed_assumption": "Yes, up to 5,000 orders; larger "
                "exports are out of scope for this story.",
            },
        ],
    },
    answers={
        "Q1": "The last 36 months, as kept by our retention policy.",
        "Q2": None,
        "Q3": "Yes, when the guest order's email address has been verified by the customer.",
        "Q4": None,
    },
    answered_fragments=["Q1: answered: The last 36 months", "Q3: answered: Yes"],
    spec_answered=_shop_spec({}),
    spec_open=_shop_spec(_SHOP_OPEN),
    criteria=[
        (
            "R1",
            "a logged-in customer with three orders",
            "they choose Download CSV on My orders",
            "a CSV file with three order rows is downloaded",
        ),
        (
            "R2",
            "a customer with orders 35 and 37 months old",
            "they download the history",
            "the file contains the 35-month-old order and not the 37-month-old one",
        ),
        (
            "R3",
            "any downloaded history",
            "it is opened in Excel",
            "the columns are order "
            "number, order date, status, items, total and currency, and accented names display "
            "correctly",
        ),
        (
            "R5",
            "a customer with 5,001 orders in the period",
            "they choose Download CSV",
            "no file is produced and the page explains the limit",
        ),
        (
            "R1",
            "a visitor who is not logged in",
            "they open the download address",
            "they are sent to the login page and no file is produced",
        ),
    ],
    criterion_r4=(
        "R4",
        "a customer whose verified email was used for a guest order",
        "they download the history",
        "the guest order is in the file and marked as a guest order",
    ),
)


# ------------------------------------------------------------------ CRM-58 (Italiano)
_CRM_REQS = [
    (
        "R1",
        "must",
        "Il sistema invia un promemoria via email al cliente quando una fattura "
        "risulta scaduta da 7 giorni e non pagata.",
    ),
    (
        "R2",
        "must",
        "Se la fattura resta non pagata, il sistema invia un secondo promemoria 14 "
        "giorni dopo il primo; non ne invia altri.",
    ),
    ("R3", "must", "Le fatture segnate come contestate non ricevono promemoria."),
    ("R4", "should", "Ai clienti con sede fuori dall'Italia il promemoria è inviato in inglese."),
    (
        "R5",
        "must",
        "Ogni promemoria inviato è registrato sulla fattura con data, ora e destinatario.",
    ),
]
_CRM_OPEN = {
    "R1": "Il sistema invia un promemoria al cliente quando una fattura risulta scaduta da "
    "DA DEFINIRE giorni.",
    "R2": "TODO: numero massimo di promemoria per fattura.",
}


def _crm_spec(reqs: dict[str, str]) -> dict[str, Any]:
    return {
        "title": "Promemoria automatici per fatture scadute",
        "summary": "Il sistema sollecita via email i clienti con fatture scadute e non pagate, "
        "escludendo quelle contestate, per ridurre i solleciti telefonici.",
        "requirements": [{"id": i, "text": reqs.get(i, t), "priority": p} for i, p, t in _CRM_REQS],
        "out_of_scope": ["Solleciti via SMS o posta.", "Calcolo di interessi di mora."],
    }


CRM_58 = _story(
    "CRM-58.json",
    clarify={
        "summary": "La richiesta chiarisce lo scopo ma non i tempi, il canale, il numero di "
        "promemoria e come riconoscere le fatture contestate.",
        "items": [
            {
                "id": "Q1",
                "kind": "ambiguity",
                "question": "Dopo quanti giorni dalla scadenza va inviato il primo promemoria?",
                "proposed_assumption": "Il giorno successivo alla scadenza.",
            },
            {
                "id": "Q2",
                "kind": "missing",
                "question": "Quanti promemoria al massimo per fattura?",
                "proposed_assumption": "Uno solo.",
            },
            {
                "id": "Q3",
                "kind": "missing",
                "question": "Come si riconosce una fattura contestata?",
                "proposed_assumption": "Dallo stato 'contestata' già presente nel gestionale.",
            },
            {
                "id": "Q4",
                "kind": "assumption",
                "question": "Il canale è l'email?",
                "proposed_assumption": "Sì, all'indirizzo amministrativo del cliente.",
            },
        ],
    },
    answers={
        "Q1": "Dopo 7 giorni dalla scadenza.",
        "Q2": "Due: il secondo 14 giorni dopo il primo.",
        "Q3": None,
        "Q4": None,
    },
    answered_fragments=["Q1: answered: Dopo 7 giorni", "Q2: answered: Due"],
    spec_answered=_crm_spec({}),
    spec_open=_crm_spec(_CRM_OPEN),
    criteria=[
        (
            "R1",
            "una fattura scaduta da 7 giorni e non pagata",
            "il sistema esegue il controllo giornaliero",
            "il cliente riceve un'email di promemoria",
        ),
        (
            "R2",
            "una fattura che ha già ricevuto il primo promemoria 14 giorni fa e resta non pagata",
            "il sistema esegue il controllo giornaliero",
            "parte il secondo promemoria e nessun altro nei giorni seguenti",
        ),
        (
            "R3",
            "una fattura scaduta nello stato 'contestata'",
            "il sistema esegue il controllo giornaliero",
            "non parte alcun promemoria",
        ),
        (
            "R5",
            "un promemoria appena inviato",
            "l'amministrazione apre la fattura",
            "vede data, ora e destinatario del promemoria",
        ),
    ],
    criterion_r4=(
        "R4",
        "un cliente con sede in Germania e una fattura scaduta da 7 giorni",
        "il sistema invia il promemoria",
        "il testo dell'email è in inglese",
    ),
)

STORIES: dict[str, Story] = {"SHOP-311": SHOP_311, "CRM-58": CRM_58}
DEFAULT_SAMPLE = "SHOP-311"
SAMPLES = {"SHOP-311": "SHOP-311.json", "CRM-58": "CRM-58.json", "HR-12": "HR-12.md"}
