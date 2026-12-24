# 8. How a fix is proven

Date: 2026-12-22. Status: accepted. A sixth check is in [record 24](0024-notice-a-false-answer.md).

## Context

A fix can pass the failing test and break something else. 7.8% of patches that passed the usual tests failed the full test suite. [arXiv 2503.15223](https://arxiv.org/html/2503.15223)

## Decision

Checks run in this order, and the first failure rejects the fix.

1. Only allowed source paths changed.
2. The test fails on the old code.
3. The test passes on the new code, as many times as [record 6](0006-always-or-sometimes.md) requires.
4. Every other test passes on the new code. One that fails is run 5 times on the old code. If it fails there too, it is an older bug and does not count against the fix.
5. Every hidden test of the rule passes.

After a failure in check 1, 3 or 4, the fixer sees why and may try again, at most twice. If check 2 fails because the test passes on the old code, the fix is set aside as "unproven", with no retry. After a failure in check 5, the attempt ends and the fixer is told nothing.

## Consequences

The proof is only as good as the tests. A fix that breaks something no test covers can be kept.
