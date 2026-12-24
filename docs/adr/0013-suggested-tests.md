# 13. Suggested tests wait for a person

Date: 2026-12-22. Status: accepted. Partly replaced by [record 21](0021-commands-for-users.md).

## Context

A fix can sit next to cases that no test covers. Nobody should have to write every test by hand, but a test that nobody checked must not decide anything.

## Decision

After each kept fix, `teruji run` asks an LLM, separate from the fixer, to suggest missing tests around it. It judges by the rules, not the code. Code then checks each suggestion: it names a rule, it is not a copy, its setup works, and it fails when the answer it checks is changed.

`teruji discover` suggests tests without an LLM, with Schemathesis. It needs `uv tool install schemathesis==4.36.1`.

Both write to the pack's `discovered/` folder, which no run reads and no lock covers. A person accepts a test by moving it to `scenarios/` or `hidden/` and approving the pack again. For a profile, the person's agent shows the suggested tests after the run, and the person replies "all", "none" or their numbers. `teruji profile accept` adds those and declines the others, and `check` locks the pack again. `--no-suggest` turns the LLM suggestions off.

## Consequences

Suggestions cost money. The first run with a real model, `teruji try --fix` on 24 December 2026, suggested 5 tests, and all 5 passed. The exam runs without them.
