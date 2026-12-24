# 22. A run fixes only when it is asked to

Date: 2026-12-24. Status: accepted.

## Context

`teruji run` fixed what it found unless `--no-fix` was given, and `teruji try` fixed only with `--fix`. So the command that a person runs on their own project was the one that needed an API key and spent money without being asked.

## Decision

`teruji run` only finds bugs, and `teruji run --fix` also fixes them. A run that only looked and found a broken promise ends with the command of a new run that fixes, on the commit that it tested. A run keeps what it was started for: `--resume` does not make it start to fix.

`--no-fix` is still accepted and changes nothing, because profiles that were made ready earlier print it.

## Consequences

The first run on a project needs no key and costs nothing. A run that fixes finds the bugs again: it does not go on from a run that only looked.
