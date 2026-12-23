# 5. Every test runs on a fresh database and app

Date: 2026-12-22. Status: accepted.

## Context

Tests that share a database pass or fail because of what ran before them.

## Decision

1. Each version of the code gets one app image and one database template, migrated and seeded.
2. Each test run creates a database from the template, starts the app on it and waits for its health check.
3. Requests go through a recording proxy that saves every request and response.
4. After the run the database is dropped. A failure first saves the table contents, the app's log and the traffic as evidence.

Every run also checks that responses match the OpenAPI file, that nothing crashed, and that a 4xx response changed nothing in the database.

Tests that send simultaneous requests call a helper, `race`. No other runn `exec` step is allowed.

## Consequences

Each failure can be replayed with its evidence. `race` finds timing bugs by chance, so it can miss them.
