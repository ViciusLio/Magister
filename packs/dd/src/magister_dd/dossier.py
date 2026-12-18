"""A synthetic vendor dossier: a draft contract, two annual reports and a security questionnaire.

Every name, number and event is invented for the demo. The dossier has three things a careful
reviewer should notice: a pending claim in the 2025 report with no provision for it, a liability
cap that also covers data breaches, and an ISO 27001 certificate that has expired.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DOSSIER_ID = "DD-2026-031"
VENDOR = "Halvard Cloudworks Ltd (synthetic)"
FILE_NAME = "dossier.json"
# Intake limits (docs/usecases/parallel-agents.md, "Intake limits"): the live budget's worst
# case is computed from them. A dossier above the page or size limit, or a reviewer's section
# above its byte limit, stops the run at intake with a message naming it: nothing is cut
# silently, because a reviewer that did not see a clause would not say so.
MAX_DOSSIER_PAGES = 300
MAX_DOSSIER_BYTES = 3_000_000  # extracted text
SECTION_LIMITS = {  # bytes of each reviewer's request text
    "legal_review": 150_000,  # the contract and the reports' litigation notes
    "financial_review": 150_000,  # statements and notes of two annual reports
    "technical_review": 60_000,  # questionnaire and certificates
}
CROSS_CHECK_LIMIT = 40_000  # bytes of structured findings the inspector reads


def build() -> dict[str, Any]:
    return {
        "dossier_id": DOSSIER_ID,
        "synthetic": True,
        "vendor": VENDOR,
        "purpose": "A three-year software contract for a document-management service.",
        "documents": {
            "contract": {
                "title": "Draft master services agreement",
                "pages": [
                    "Parties: the Customer and Halvard Cloudworks Ltd. Term: three years from "
                    "signature, renewing automatically for further one-year periods.",
                    "Clause 9 (Liability): each party's total liability is capped at the fees "
                    "paid in the three months before the claim. The cap also applies to breaches "
                    "of the data protection clauses.",
                    "Clause 12 (Termination): the Customer may terminate only for material "
                    "breach, with 180 days' notice. There is no termination for convenience.",
                    "Clause 15 (Data processing): the Vendor may add sub-processors with 7 days' "
                    "notice. Governing law: the State of Delaware.",
                ],
            },
            "annual_report_2025": {
                "title": "Annual report 2025",
                "pages": [
                    "Revenue grew to 41.2 million EUR (2024: 38.9 million EUR).",
                    "Operating profit was 2.5 million EUR, an operating margin of 6.1%.",
                    "Note 14 (Litigation): in March 2025 a former customer filed a claim of "
                    "6.5 million EUR alleging service failures. The company disputes the claim. "
                    "No provision has been recognised.",
                    "Balance sheet: current assets 14.0 million EUR, current liabilities 12.6 "
                    "million EUR, borrowings 18.0 million EUR, equity 11.0 million EUR.",
                ],
            },
            "annual_report_2024": {
                "title": "Annual report 2024",
                "pages": [
                    "Revenue was 38.9 million EUR (2023: 35.1 million EUR).",
                    "Operating profit was 3.1 million EUR, an operating margin of 8.0%.",
                    "Balance sheet: current assets 13.1 million EUR, current liabilities 10.2 "
                    "million EUR, borrowings 15.5 million EUR, equity 10.4 million EUR.",
                ],
            },
            "security_questionnaire": {
                "title": "Security questionnaire and certifications",
                "pages": [
                    "ISO/IEC 27001 certificate issued on 2022-11-04, valid for three years. "
                    "SOC 2 Type II report for the period ending 2025-06-30.",
                    "Incidents: in February 2025 a credential-stuffing attack exposed 212 user "
                    "accounts; affected customers were notified after 9 days.",
                    "Sub-processors: two hosting providers in the EU and one support desk "
                    "outside the EU. Encryption at rest and in transit.",
                ],
            },
        },
        "financials": {
            "2025": {
                "revenue": 41.2,
                "operating_profit": 2.5,
                "current_assets": 14.0,
                "current_liabilities": 12.6,
                "borrowings": 18.0,
                "equity": 11.0,
            },
            "2024": {
                "revenue": 38.9,
                "operating_profit": 3.1,
                "current_assets": 13.1,
                "current_liabilities": 10.2,
                "borrowings": 15.5,
                "equity": 10.4,
            },
        },
    }


def write(folder: Path) -> dict[str, Any]:
    """Write the dossier into `folder` (created if needed) and return it."""
    folder.mkdir(parents=True, exist_ok=True)
    data = build()
    (folder / FILE_NAME).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data
