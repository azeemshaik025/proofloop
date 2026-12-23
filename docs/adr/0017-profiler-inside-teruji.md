# 17. The profiler is part of Teruji, joined only by the pack

Date: 2026-12-24. Status: accepted.

## Context

People should install one thing and learn one command. Writing packs is still a different job from running them.

## Decision

The profiler lives in `teruji/profile/`, and `teruji profile` runs it. Only `teruji/cli.py` imports it. A pack is all that passes from the profiler to a run.

## Consequences

One install gives both. A change to the pack format and to the profiler can land in the same commit.
