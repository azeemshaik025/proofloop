# Stage 4: score it

Spec: `docs/superpowers/specs/2026-12-22-autonomous-testing-framework-design.md`

Goal: a number for found, truly fixed, falsely reported and wrongly fixed bugs, on bugs the framework has never seen.

## Parts

| File | Does |
|---|---|
| `teruji/exam.py` | Plants a change, runs the framework on it, grades the result, adds up the scores |
| `exam/practice.py` | 10 practice bugs, used while building |
| `exam/blog.py` | The exam: 40 bugs with a grader each, and 30 harmless changes |

## Rules, fixed before the first exam run

- The pack was locked before any exam bug was written. Bugs and graders come from the app's code and docs, not from the pack.
- `teruji exam --verify` proves that each grader accepts the correct app and rejects its own bug.
- The framework is committed before the exam and not changed during it. The exam names that commit.
- Every copy is one commit called "Blog API", so nothing in the repository names the bug.
- Copies run in a shuffled order with a fixed seed, one full round at a time. If time or money ends early, finished rounds still give a fair score, marked as partial.
- A grader runs 3 times on fresh databases, because a race can go right by chance.
- A run that stops because of its setup is continued, twice at most. If it still stops, it is reported and not scored.
- Settings: 1 clean pass per scenario, 1 fixer, 2 resubmissions, at most $1.50 and 45 minutes per run, 3 copies at a time with 2 workers each. The default is 5 clean passes. One pass fits three rounds into a night, but it finds fewer rare bugs and gives false alarms fewer chances to appear.

## Practice

10 of 10 bugs were found, fixed and passed their graders, at $0.15 to $0.36 each. Nothing failed, so there was nothing for more fixers to improve, and 1 fixer against 3 was not measured.

## Weaknesses to state with the score

- The bugs were written by Claude, and so are the fixes. The spec asks for bugs from another vendor's model, and no such key was available.
- The same author wrote the hand-written pack, the bugs and the graders.
- All bugs are small edits in one app of about 1,200 lines.
