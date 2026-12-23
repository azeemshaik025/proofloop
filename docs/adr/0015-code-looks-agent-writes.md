# 15. Code looks, an agent writes, code tests

Date: 2026-12-24. Status: accepted.

## Context

Finding out what a project is should be free and give the same answer every time. Writing promises from docs needs an AI, and an AI can be wrong.

## Decision

`teruji profile look` works out the project without AI: its kind, language, framework, database, migrations, other services, logins, API file and docs. It names the file each finding comes from, except for logins.

An AI writes the promises and their tests: the person's own coding agent ([record 19](0019-own-agent-writes.md)), or the built-in `teruji profile write`. It reads the code to start the app, to reach what each test needs, and to find input that could break a promise. The docs decide what is correct.

`teruji profile check` runs the tests on the app without AI and lists what to correct. It runs nothing until every test has its steps, and on the same commit it skips tests that already passed. The writer is done when `check` has nothing left, not when it thinks it is done. `write` runs the same loop: one first draft and at most 5 rounds of corrections. It stops early when its AI changes nothing after a problem was reported.

## Consequences

A framework that `look` doesn't know is not recognised, and the person has to name the kind.
