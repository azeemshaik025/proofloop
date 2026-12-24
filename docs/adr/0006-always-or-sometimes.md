# 6. Tell "always" bugs from "sometimes" bugs

Date: 2026-12-22. Status: accepted.

## Context

Some bugs show up only now and then, such as races. Calling them flaky hides real bugs.

## Decision

After a failure, the test runs 4 more times.

- All 5 fail: the bug is "always".
- Any pass: the bug is "sometimes". The test runs 20 more times to estimate its failure rate `f`.

A fix must then pass `max(5, ceil(ln(0.05) / ln(1 - f)))` times.

| Failure rate | Passes |
|---|---|
| Always, or 1 in 2 | 5 |
| 1 in 5 | 14 |
| 1 in 10 | 29 |
| 1 in 20 | 59 |

If none of the 20 runs fail, the bug is too rare to prove a fix. So no model is asked for one, and the report says in how many runs the test failed.

## Consequences

Rare bugs cost more runs. The formula gives 95% confidence only if runs are independent and `f` is right, and 20 runs estimate `f` roughly.
