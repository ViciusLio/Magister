# EU AI Act

> **This page is a mapping of features to obligations, not legal advice and not a certification.**
> Whether a given deployment is compliant depends on its risk class, its operator and its
> context. Have it reviewed by your legal counsel. Per-pack mappings are planned and will be
> flagged for legal review; the first one ships with the HR pack (below).

## Where the dates stand

Regulation (EU) 2026/1744 (the "omnibus") postponed the high-risk rules: **2 December 2027** for
Annex III systems (which include several employment uses) and **2 August 2028** for Annex I
products. *To be verified against the Official Journal*: on 2026-12-17 these dates and the
regulation number were checked only against secondary sources (law firms and AI Act trackers),
not against the published text. Verify the current text before relying on a date. In Italy, Law 132/2025 has applied
since 10 October 2025; its Article 11 concerns AI in the workplace, including informing workers.

## What Magister gives you

| AI Act topic | What Magister provides | What stays with you |
|---|---|---|
| Art. 9 risk management | Lines with declared gates, budget and side-effect rules, frozen at run time | The risk assessment itself |
| Art. 12 record-keeping | Per-run hash-chained log of events, model calls and decisions, verifiable with a command | Retention policy, protecting and anchoring the log |
| Art. 13 transparency | Provenance of every artifact: producer, inputs, model, decision | Instructions for use and information to deployers and affected people |
| Art. 14 human oversight | Gates that bind data flow, separation of duties, decisions tied to what was seen, Andon to stop the line | Competent, trained and not overloaded people |
| Art. 15 accuracy, robustness, cybersecurity | Deterministic checks, budget limits, a [threat model](security/threat-model.md) | Model quality, infrastructure security, testing |

## GDPR Article 22

Solely automated decisions with significant effects face limits, and the Court of Justice
(SCHUFA, C-634/21) read "decision" broadly: a score that largely determines another party's
decision can count. Magister makes human intervention **demonstrable** (who decided, what they
saw, when). Whether that intervention is meaningful enough for your case is a judgment for you
and your adviser.

## Honest limits

- No software can make a person think. The design reduces reliance on attention alone ([Guarantees](guarantees.md)).
- Magister does not classify your system's risk level.
- Planned: a mapping per pack, and waivers. External anchoring of audit heads exists but is
  opt-in and off by default ([Signed checkpoints and anchors](audit-anchoring.md), ADR 0022).
- The HR pack (hiring round, high-risk under Annex III, point 4(a)) carries its own
  [AI Act and GDPR mapping](../packs/hr/README.md#ai-act-and-gdpr-mapping). It is a demo on
  synthetic candidates, not a compliant product, and its mapping needs review by counsel.
- Pending: the mapping above does not yet cover Control Room live lines ([ADR 0010](adr/0010-control-room-live-lines.md), Proposed): who may start a run with a real model, the persistent spend ledger, and prompts sent to an external provider. To be reviewed with legal counsel before relying on it.
