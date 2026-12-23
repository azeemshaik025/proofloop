# Stage 2: fix bugs

Spec: `docs/superpowers/specs/2026-12-22-autonomous-testing-framework-design.md`

Goal: a confirmed bug is fixed, proven, reviewed and merged to `stabilized`, or parked with its reasons, with nobody watching.

## Parts

| File | Does |
|---|---|
| `teruji/agents.py` | Starts an agent container, passes it a job, returns its answer and cost |
| `teruji/agent/` | What runs inside: the SDK runner and the key proxy |
| `teruji/fix.py` | One step of a fix per call: ask, prove, review, merge or park |
| `teruji/kit/compare.py` | Differences between old and new responses, for the reviewer |

## States of an attempt

`new` → `proposed` → `proven` → `approved` → `merged`

It can leave that path as `failed` (timeout, cap, empty or oversized patch), `gave up`, `rule looks wrong`, `rejected` (a proof check failed), `unproven` (the old code no longer fails) or `blocked` (by the reviewer). A rejection by checks 1 to 4 adds a new attempt for the same fixer, twice at most. A rejection by a hidden variant does not.

Every state change is one database write. After a crash the loop reads the states and repeats only the unfinished step.

## Choices the spec leaves open

- `try_change` is a tool call answered by the host over the container's stdin, so the container needs no route to the app. It runs the scenario once, or 5 times for a "sometimes" bug, and is limited to 15 calls.
- A patch over 400 changed lines is a failed attempt.
- A resubmission continues the same conversation and shares its $3.
- If the reviewer gives no answer twice, the fix counts as blocked.
- A model API error stops the run. It says nothing about the bug.
- Fixes are commits built with a temporary git index instead of a worktree. The checkout, index and hooks are not touched.

## Checks

- With fake agents: each outcome above, a kill before and after every database write, a special-cased fix caught by a hidden variant, an edit or link outside the allowed folders.
- With Docker: from inside an agent container, the internet, the model API without the proxy, the host, the pack, git history, the key and writing outside the source folders are all out of reach.
- Live: one planted bug, then five in one app.
