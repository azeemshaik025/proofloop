# 24. A test that proves a fix must notice a false answer

Date: 2026-12-24. Status: accepted.

## Context

The proof in [record 8](0008-proof.md) is only as good as its tests. So a profile is ready only when every test that passes also notices a false answer from the app.

A test that fails cannot be asked that, and the test of a bug fails until the bug is fixed. The same is true for a hidden test that the bug breaks. If one of them notices too little, it could prove a wrong fix.

## Decision

The proof gets a sixth check, after the hidden tests. The test of the bug and the hidden tests of its rule run again on the new code. This time the app's answer to their proof steps is false, once in its status. If the answer is a success with a body, it is also false once in its body and headers. Each of these runs must fail.

If a test still passes, the bug is set aside, and the report names the test. The fixer gets no second try, because the test is at fault and not the fix. A test that has noticed the false answers is not asked again in the same run.

## Consequences

- A correct fix is not kept when one of its tests notices too little. The bug waits until someone corrects that test.
- The first fix for a rule needs a few more test runs, and no more model calls.
