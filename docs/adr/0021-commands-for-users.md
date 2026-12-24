# 21. Only what a user needs is a command

Date: 2026-12-24. Status: accepted.

## Context

`teruji --help` listed seven commands, and two of them were not for a user. `teruji discover` proposed tests from random requests. It needed Schemathesis, installed by hand. Its proposals needed an edit by hand before a profile showed them, and no record says that it found a bug. `teruji exam` scores Teruji itself on our sample app, so only someone who works on Teruji needs it.

## Decision

Both leave the program. The code of `discover` is deleted, and this replaces its sentence in [record 13](0013-suggested-tests.md). The exam of [record 12](0012-exam.md) is unchanged and moves out of the package:

    uv run python -m exam exam/blog.py --pack packs/blog --source targets/blog --name blog

## Consequences

A user sees five commands: `run`, `try`, `report`, `profile` and `approve`. Nothing suggests tests without a model any more.
