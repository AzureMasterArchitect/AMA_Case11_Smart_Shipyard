---
name: check-traceability
description: 'Check and fix requirement traceability in Smart Shipyard: every requirement in Specification/02-requirements.md (FR, NFR, SEC, DATA, DEP) is named by at least one test, every test names the IDs it covers in a Covers docstring, and no test names an unknown or deprecated ID. Use when asked to check traceability or coverage of requirements, add or deprecate a requirement ID, write the Covers docstring of a new test, or fix a failing spec_traceability gate in CI.'
argument-hint: 'Requirement IDs or test files to check, or the traceability error to fix'
---

# Check requirement traceability

Spec-driven development (CON-07) ties every requirement to tests. [`scripts/spec_traceability.py`](../../../scripts/spec_traceability.py)
reads the requirement IDs defined in [Specification/02-requirements.md](../../../Specification/02-requirements.md), the
`VAL-*` criteria named in the specifications, and the `Covers:` line of every `test_*` function under `tests/`.

## When to use

- After adding a test, a requirement or a validation criterion.
- When the `traceability` gate of CI fails.
- When you review whether a feature is covered by tests.

## Procedure

1. **Run the report:**

   ```bash
   python scripts/spec_traceability.py --strict             # what CI runs
   python scripts/spec_traceability.py --strict --verbose   # plus the number of tests per requirement
   python scripts/spec_traceability.py --json .local/traceability.json
   ```

   Exit code 0 means no problem. Unknown and deprecated IDs always fail; with `--strict`, uncovered requirements and
   untraced tests fail too. Constraints (`CON-*`) don't need tests.
2. **Fix what the report lists:**

   | Section | Fix |
   |---|---|
   | Unknown IDs | Correct the typo in the test, or define the requirement in 02 first |
   | Deprecated IDs named by tests | Name the replacement ID that the deprecated row points to |
   | Uncovered requirements | Add or extend a test that verifies the requirement, and name the ID |
   | Validation criteria without tests | Name the `VAL-*` ID in the test that performs that validation |
   | Untraced tests | Add a `Covers:` docstring to the test, or to its module |

3. **Write the docstring.** One line in the docstring of the test function names the requirement IDs, then the
   validation IDs in parentheses:

   ```python
   def test_missing_token_is_401(entra_api: CommitApi, make_proposal: Callable[..., Proposal]) -> None:
       """Covers: SEC-03 (VAL-U09)."""
   ```

   A module docstring with `Covers:` applies to the tests of that module that have none. Name only the IDs that the
   test really verifies; look them up in 02 (the `Validated by` column lists the expected `VAL-*` IDs).
4. **Add or change a requirement** in 02 before or with the code (CON-07):
   - Requirements are table rows `| ID | Pri | Requirement | Validated by |` with priority `M` or `S`; constraints
     are rows `| CON-xx | Constraint |`. A `VAL-*` ID exists once a specification names it.
   - Take the next free number. Never renumber; deprecate with `| ~~FR-xx~~ | … deprecated, replaced by FR-yy |`.
   - Run the report: a new requirement appears as uncovered until a test names it.
5. **Run the tests** of the files you touched, then all gates with the [`run-tests`](../run-tests/SKILL.md) skill.

## Rules

- Never name an ID only to silence the report; the test must verify the behaviour that the requirement describes.
- Keep the table format of 02: the script reads rows that start with `| <ID> |`.
- Write IDs exactly (`FR-05`, not `FR-5` or `FR05`).

## References

- [Specification/README.md](../../../Specification/README.md) ("Conventions"): IDs, traceability and golden numbers.
- [Test conventions](../../instructions/tests.instructions.md).
