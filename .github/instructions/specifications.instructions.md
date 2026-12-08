---
description: "Rules for writing and changing the Smart Shipyard specifications"
applyTo: "Specification/**"
---
# Specifications

- The specifications are the source of truth (CON-07): behaviour changes here first or together with the code. Keep
  `Specification/README.md` (document map and conventions) current.
- IDs are stable: `FR`, `NFR`, `SEC`, `DATA`, `DEP` and `CON` in 02, `ADR-xx` in 04 and the `VAL-*` criteria. Never
  renumber or reuse one; deprecate it with `~~ID~~ … deprecated, replaced by …`. A new requirement gets the next free
  number, a priority (`M` or `S`) and the `VAL-*` IDs that will prove it.
- Keep the table formats. `scripts/spec_traceability.py` reads the rows of 02
  (`| ID | Pri | Requirement | Validated by |`), and `tests/infra` parses the tables of 08 (file layout, parameters,
  RBAC, settings, outputs, networking) and the `azure.yaml` block of 08 §10.1. Renaming such a heading or reordering
  columns breaks them.
- The golden numbers in 05 §8 come from the deterministic code and the seed data. Change them only together with the
  generator, the golden tests and `evals/scenarios.json` (`seed-data` skill).
- The Pydantic models in `src/shared/shipyard_common/contracts.py` are authoritative for field details; 06 describes
  them and changes with them.
- Scope: nothing that 01 lists as out of scope (CON-08); one subscription, one region and synthetic data (CON-06).
- Documents 09–13 in the document map are planned but not written yet; don't refer to their content.
- Write in English (CON-01), in short, precise sentences. Prefer tables for rules that tests check.
