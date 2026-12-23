# 14. Hidden tests look for bugs last

Date: 2026-12-23. Status: accepted.

## Context

Hidden tests ran only to check a fix. In the first exam, 7 of the 10 missed bugs had a hidden test that should have failed, and no run ever used it.

A hidden test that the fixer has seen proves little. The other hidden tests of its rule often passed before the fix too, so they would also accept a fix for only the case that was shown.

## Decision

When every other test is settled, each hidden test runs once on the current code. A failure becomes a bug like any other. After a kept fix the code is new, so the search runs again. Tests that passed on that code during the proof are not repeated.

The fixer of such a bug never sees the test. It gets the rule, its quote, how often the test fails, and which visible tests of the rule pass. Its way to try a change runs only those visible tests.

The proof is the one in [record 8](0008-proof.md), with one difference. If check 3 fails, the fixer learns only that the rule is still broken.

If a bug of the same rule is already parked, the new one is confirmed, reported and parked without asking a fixer, which would know no more than the last one.

`--hidden-passes 0` turns the search off.

## Consequences

- [Record 7](0007-closed-container.md) still holds: no fixer sees a hidden test. A kept fix works on a case its fixer did not know.
- Some bugs are found and not fixed, above all for broad rules. They are parked with their evidence.
- Each search of the sample app is 138 more test runs.
- Exam results with the search cannot be compared with run `e1`. An exam with `--hidden-passes 0` can.
- No exam has measured this yet.
