# 11. One SQLite file holds a run

Date: 2026-12-22. Status: accepted.

## Context

A run can last hours, and it can crash.

## Decision

One SQLite file holds runs, results, bugs, fix attempts, costs and suggestions. Each step is saved before the next one starts. Evidence files sit in one folder per test run.

After a crash, `teruji run --resume` redoes the unfinished step from a clean state.

## Consequences

A crash during an LLM call repeats that call and its cost. `--resume` reads what the lost call cost from the key container, if no other Teruji has removed it by then.
