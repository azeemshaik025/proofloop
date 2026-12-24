# 16. Stop before spending money

Date: 2026-12-24. Status: accepted. Partly replaced by [record 23](0023-ask-what-the-project-is.md).

## Context

Promises that cannot run are money wasted.

## Decision

`teruji profile look` is free. `look` and `check` take the kind of project from the code, and the person can name it with `--kind`. `look` says so when the code looks like another kind. A project that cannot be tested yet stops with the reasons, before anything is spent. `look` does not repair it.

`teruji profile write` names the kind and asks before it spends money. It stops at `--max-usd`, $10 by default. The cap counts every finished call of the draft, also when `--resume` goes on with one that stopped. A call that was cut off is not counted.

## Consequences

Today only an `api-backend` with PostgreSQL gets past `look`. Another service, such as Redis, stops it too, unless the person adds `--without redis`. Web and wallet frontends are recognised and stopped. This is read from the code. No paid run has tested the cap across a resume yet.
