# 3. Keep the loop, the kit and the pack apart

Date: 2026-12-22. Status: accepted.

## Context

Teruji is meant to work on many kinds of projects. Today it supports one: API backends.

## Decision

Teruji has three layers.

| Layer | Knows about | Changes per project |
|---|---|---|
| Loop | Tests, results, bugs, fixes, limits | No |
| Kit | One kind of project. The API kit knows Docker, PostgreSQL, HTTP and runn | No |
| Pack | One project's setup, rules and tests | Yes |

The loop asks the kit to build a version of the code, run a test against it, and clean up. The loop never mentions HTTP.

## Consequences

Only `teruji/loop.py` is free of API details today. The fixer's prompts in `fix.py` and the pack checks in `pack.py` and `check.py` know about HTTP, migrations and OpenAPI, so a second kind of project will change those too. There is no plugin system. The boundary will be reworked when the second kit exists.
