# Stage 3: draft packs with AI

Spec: `docs/superpowers/specs/2026-12-22-autonomous-testing-framework-design.md`

Goal: `teruji pack` turns a repository into a checked pack that only needs a person's approval.

## How it works

1. The profiler reads a copy of the committed code, without git history, and writes `app.yaml`, `repo.md` and one file per rule holding the quote, the scenarios and the hidden variants. One file per rule keeps the number of writes low.
2. Code expands the draft into the pack format.
3. Code checks it: valid files, the app starts, two resets match, quotes are in their source, every scenario runs, and every scenario fails when its proof response is falsified.
4. Problems go back to the same conversation, at most 5 times.
5. A scenario that the app fails is questioned once. If the profiler keeps it, it is listed first for approval as a real bug or a wrong rule.

`teruji approve` runs all checks again on the whole pack before it writes the lock.

## Checks

- With a fake profiler: expansion, bad drafts, the feedback rounds and their limit.
- Live: draft a pack for the blog app, then compare it with the hand-written one by the planted bugs that each finds.
