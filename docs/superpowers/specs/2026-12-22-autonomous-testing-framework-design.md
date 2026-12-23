# Autonomous testing framework: design

Date: 2026-12-22. Status: approved.

This is a fresh build. It replaces the plan in `README.md` to extract a framework from existing code.

## Purpose

Point the framework at a backend repository and walk away. It runs approved scenarios, proves what is broken, fixes it, proves the fix, and repeats until every scenario passes or is parked with its evidence.

One principle decides every design choice: AI proposes, code proves. An agent can guess anything, but nothing counts until a deterministic check confirms it.

A person acts at two points: approving the rules before a run, and promoting fixes to `main` after it.

## Scope of version 1

In scope:

- HTTP API backends. A missing Dockerfile or OpenAPI file is drafted into the pack
- PostgreSQL databases
- One repository and one run at a time, on an Apple silicon Mac

Out of scope:

- Frontends, command-line tools and other project types
- MySQL, SQLite and other databases
- Stand-ins for outside HTTP services
- Control of the clock or randomness inside the app
- Running the repository's own test suite as part of the proof
- Merging to `main`, pushing, or opening pull requests

## Layers

| Layer | Knows about | Changes per repository |
|---|---|---|
| Loop | Scenarios, results, bugs, fixes, limits | No |
| Backend kit | Docker, PostgreSQL, HTTP, runn | No |
| Repo pack | One repository's setup, rules and scenarios | Yes |

The loop never mentions HTTP. It asks the kit for three things: build this version of the code, run this scenario against that build, clean up. There is no plugin system. The boundary gets reworked when a second kit exists.

The second repository tests the split: supporting it must not need a change to the loop.

## Repo pack

A pack lives in the framework's folder at `packs/<repo>/`, never inside the repository under test. Fixers cannot see it.

```
packs/<repo>/
  repo.md        what the app does, for people and agents
  app.yaml       compose file, health check, migrate and seed commands,
                 source paths a fixer may change, validator exceptions
  openapi.yml    a copy of the repository's, or a draft if it has none
  Dockerfile     only if the repository has none
  rules.yaml     each rule with its source file and exact quote
  scenarios/     runn files, each naming the rule it tests
  hidden/        runn files used only to prove fixes
  discovered/    proposed runn files that wait for a person
  pack.lock      hash of everything above, written on approval
```

Every rule has at least one scenario and at least two hidden variants. For the rule "only the author can see a draft":

- Scenario: Bob requests Alice's draft and gets 404.
- Hidden: Carol requests it, a logged-out visitor requests it, and the draft is absent from the public list.

### Making a pack

1. The profiler agent drafts the pack from the docs, OpenAPI file, database schema and existing tests. It reads code to learn how to start the app, never to decide what is correct.
2. Code checks the setup. The app must become healthy, and two resets must give identical data. Errors go back to the profiler, at most 5 times.
3. Code checks the sources. A rule whose quote is not in the named file is marked as a guess.
4. Code checks the scenarios. The recording proxy tampers with the response each scenario depends on. A scenario that still passes is rejected.
5. A drafted OpenAPI file describes the code, so an answer that differs from it is a mistake in the draft, never a bug.
6. Code runs every scenario and hidden variant on the current app. Rules the app already breaks are listed first for approval, because each is a real bug or a wrong rule.
7. The user approves, which writes `pack.lock`.

A run refuses to start if the pack does not match its lock.

### Finding more scenarios

Two things propose scenarios. Both write to `discovered/` in the pack, which no run reads and the lock does not cover.

- `discover` runs Schemathesis against the app, outside the unattended loop, and proposes each failure.
- At the end of a run, once per merged fix, a suggester agent looks for cases around the fix that no scenario covers. It is not the fixer, and it judges by the rules, not the code. Code then checks each case: it names a rule, it is not a copy, its setup steps work, and it fails when the answer is falsified. A case that fails is also run on the code from before the fixes, so the report can say whether a fix caused it.

A person accepts a case by moving it to `scenarios/` or `hidden/` and approving the pack again. The exam runs without suggestions.

## The loop

| Step | Done by | What happens |
|---|---|---|
| Pick | Code | Choose the next unsettled scenario |
| Reset | Kit | Clean database copy, fresh app process |
| Run | Kit | Send the requests, save the evidence |
| Check | Kit | Apply every validator |
| Confirm | Code | Rerun a failure and label it |
| Fix | AI | Up to 3 fixers, each in its own container |
| Prove | Code | Run the proof below |
| Review | AI | Block a fix, or let it through |
| Merge or park | Code | One commit on `stabilized`, or a parked bug |

One bug is handled at a time. The proven code is then exactly the merged code.

### Picking

A scenario is settled when it has 5 clean passes on the current commit, or when it is parked. Pick the unsettled scenario with the fewest clean passes on the current commit. Break ties by: failed before, then least recently run, then id.

A merge creates a new commit, so counts start again. Passes recorded while proving that fix count, because the code is the same.

### Three kinds of failure

| What failed | Response |
|---|---|
| The app | Confirm it, then fix it |
| An agent: timeout, cap reached, invalid output | Count a failed attempt |
| The setup: database, Docker, or the unmodified app will not start | Retry once, then stop the run |

If the app will not start with a fixer's change applied, the fix is rejected.

### Stopping

A run ends when every scenario is settled, or when it reaches its time or money cap. It writes a report of what was found, fixed and parked, with cost and evidence for each.

### Saved state

One SQLite file holds runs, steps, bugs, fix attempts and costs. Each step is recorded before the next one starts. After a crash, the unfinished step is redone from a clean state. A crash during an agent call repeats that call and its cost.

Evidence files sit in a folder per attempt, and the database stores their paths.

### Starting limits

These are settings. The practice round decides their final values.

| Limit | Starting value |
|---|---|
| Fixers per bug | 1, later up to 3 |
| Turns per fixer | 40 |
| Cost per fixer | $3 |
| Resubmissions per fixer | 2 |
| Cost per run | $50 |
| Time per run | 8 hours |

The SDK checks its cost cap between responses, so one response can go over it.

## Clean runs

1. Build the app image once per code version.
2. Build a database template once per code version: migrate, then seed.
3. For each run, create a database from the template and start the app on it.
4. Wait for the health check.
5. Run the scenario through the recording proxy.
6. Drop the database. After a failure, keep it until the bug is closed.

The proxy sits between runn and the app. It saves every request and response, fingerprints the database for the side effects validator, and does the tampering used to check packs.

Scenarios that need simultaneous requests call a helper, `race`, from a runn `exec` step. The pack check rejects any other `exec` step.

## Validators

All validators are code. One failure fails the run.

| Validator | Checks | How |
|---|---|---|
| Scenario | Expected status, body and database rows | runn assertions |
| API spec | Responses match the OpenAPI file | runn's OpenAPI validation, responses only |
| Crash | No 500 responses, no crash messages in the logs | Proxy record and app logs |
| Side effects | A 4xx response changed nothing in the database | Table hashes before and after |

The last three apply to every scenario. The side effects validator is off while `race` runs, because simultaneous requests cannot be told apart. Table hashes suit small seed data. A large database would need another method.

`app.yaml` lists exceptions, such as a table that records failed logins.

## Always or sometimes

After a failure, run the scenario 4 more times.

- All 5 fail: the bug is "always".
- Any pass: the bug is "sometimes". Run 20 more times to estimate its failure rate `f`.

A "sometimes" bug is still a bug. It is never dismissed as flaky.

Clean passes needed to prove a fix: `max(5, ceil(ln(0.05) / ln(1 - f)))`.

| Failure rate | Passes |
|---|---|
| Always, or 1 in 2 | 5 |
| 1 in 5 | 14 |
| 1 in 10 | 29 |
| 1 in 20 | 59 |

If none of the 20 runs fail, the bug is too rare to prove. It still goes to a fixer and must pass 59 times, but the patch is parked as "unproven" and not merged.

The formula gives 95% confidence only if runs are independent and `f` is right. Twenty runs estimate `f` roughly.

Five passes do not rule out unseen rare bugs. One that appears in 1 run of 10 passes 5 runs in a row 59% of the time.

## Fixing

Each fixer runs the Claude Agent SDK inside a Docker container.

It receives a copy of the code without git history, the rule and its source quote, the failing scenario's requests, responses, logs and database rows, and the bug's label. It is told that the rule must hold everywhere, not only in this scenario.

| Can | Cannot |
|---|---|
| Read the app's code and its existing tests | See the pack, hidden variants or git history |
| Change the source paths listed in `app.yaml`, including migrations | Change anything else |
| Call `try`, which runs the failing scenario on its change in a separate container | Reach any network address except the model API and `try` |
| Answer "cannot fix" or "the rule looks wrong" | Merge anything |

Both answers end that attempt. If no fix survives, the bug is parked, and any "rule looks wrong" reason is shown first in the report.

A proxy container is the only way out of the fixer's network. It adds the API key, so the key never enters the fixer's container.

All agent calls go through one file, so another SDK can replace this one. The model is a setting for each role, with `claude-opus-5-6` as the default for all four.

## Proof

Checks run in this order, and the first failure rejects the fix.

1. Only allowed source paths changed.
2. The scenario still fails on the old code. For a "sometimes" bug, it must fail at least once within the required number of passes. Otherwise the patch is parked as "unproven".
3. The scenario passes on the new code, as many times as its label requires.
4. Every other scenario passes once on the new code. If one fails, run it 5 times on the old code. If it fails there too, it is an older bug and does not count against the fix.
5. Every hidden variant of the rule passes once on the new code.

After a failure in checks 1 to 4, the fixer sees the reason and may resubmit, at most twice. After a failure in check 5, the attempt ends and the fixer is told nothing.

The framework also compares old and new responses across all scenarios, with ids and timestamps replaced by numbered placeholders. Differences do not reject a fix. The reviewer sees them.

## Review

If several fixes pass, the one with the fewest changed lines goes first.

The reviewer is a separate agent with no memory of the fixing. It sees the change, the rule, the evidence and the response differences. It returns "block" with a reason, or "no objection". It cannot approve a fix that failed the proof.

A blocked fix is dropped and the next one is reviewed. If none remain, the bug is parked with its patches and the reasons.

## Merging

Fixes go to a `stabilized` branch in the repository under test, through a separate worktree, so the user's checkout is untouched. Each fix is one commit with a one-line message. The proof is in the report. The framework never touches `main` and never pushes.

## Commands

| Command | Does |
|---|---|
| `teruji-profiler` | Work out what a repository is, then draft and check its pack. It has its own repository |
| `approve` | Show the pack for approval and lock it |
| `run` | Run the loop |
| `report` | Print the report for a run |
| `discover` | Propose scenarios with Schemathesis |
| `exam` | Score the framework on planted bugs |

Datasette over the SQLite file shows live progress and cost.

## Scoring

The target is a fork of `c4ffein/realworld-django-ninja` with a draft and publish feature and an editor role added. Upstream names, history and tests are removed from it, so fixers cannot look up the expected behaviour.

### Rounds

1. Practice: 10 planted bugs, used while building and never scored.
2. Exam: 40 new bugs, one per copy of the app, and 30 copies with harmless changes and no bug. Each copy runs 3 times.
3. Real bugs: an open-source backend from Defects4REST, after version 1.

The framework is frozen before the exam. The user decides whether to run it after seeing the cost per bug from practice.

### The 40 bugs

| Kind | Count |
|---|---|
| Validation, search and paging | 16 |
| Permissions | 10 |
| Data and state | 8 |
| Simultaneous requests | 3 |
| Error handling | 3 |

The pack is approved and locked before any bug is planted. Bugs follow patterns from real defects and are written by hand or drafted by a model from a different vendor than the fixer. Each bug has a grader test that fails with the bug and passes without it. The framework never sees the graders.

### Scores

| Score | How it is counted | Pass | Redesign |
|---|---|---|---|
| Found | A confirmed failure that the correct app does not have, in at least 2 of 3 runs | 32 of 40 | Under 20 |
| Truly fixed | A merged fix that passes the grader, in at least 2 of 3 runs | 24 of 40 | No limit |
| False alarms | A bug-free copy with a confirmed failure in any run | At most 1 of 30 | 3 or more |
| Wrong fixes | A bug with a merged fix that fails the grader in any run | At most 2 of 40 | Over 1 in 5 of all merged fixes |

Also recorded: cost and time per bug, bugs that no scenario reaches, and disagreement between runs. A bug that no scenario reaches counts as missed.

Bugs in the added draft and editor code are also reported separately, because no model has seen that code. A large gap between the two groups suggests the fixer is recalling the original code instead of diagnosing.

## Testing the framework

These tests use fake agents and cost nothing.

- Kill the process at every step and resume. No finished step may repeat.
- Stop the database mid-run. The run must stop without reporting an app bug.
- Return invalid output, timeouts and oversized patches from the fake agent. Each must count as a failed attempt.
- Submit a fix that special-cases the failing input. A hidden variant must reject it.
- Submit a fix that edits a file outside the allowed paths. Check 1 must reject it.
- Unit tests cover picking, the passes formula and the placeholder comparison.

From inside a fixer container, reaching the internet, reading the pack, reading git history and writing outside the source paths must all fail.

## Tools

| Part | Tool | Fallback |
|---|---|---|
| Start the app | Docker Compose | None needed |
| Clean database | PostgreSQL template databases | None needed |
| Scenarios | runn | Hurl, with database checks in our code |
| Finding scenarios | Schemathesis | EvoMaster |
| Agents | Claude Agent SDK | OpenHands SDK |
| Watching | Datasette | Plain logs |

The framework is written in Python. It has its own code for the loop, saved state, fixer containers, recording proxy, `race`, response comparison and scoring.

The tools are chosen from documentation and source code. Stage 1 tests them.

## Build order

Each stage gets its own implementation plan and ends with something that runs.

1. Find bugs without AI. The loop, the backend kit, a hand-written pack for the target app and fake agents. It starts with a tool trial:
   - A database reset takes under 0.5 seconds.
   - runn reports expected and actual values for a failed status, body and row check. If it cannot, use Hurl.
   - Schemathesis finds planted bugs, and the same seed replays the same run.
2. Fix bugs. One fixer, the proof, the reviewer, merging, and containment tests.
3. Draft packs with AI. The profiler, its checks and approval.
4. Score it. The practice round, 1 fixer against 3, then the exam.

## Known limits

- The proof is only as good as the scenarios. A fix that breaks something no scenario covers can be merged.
- `race` finds timing bugs by chance.
- A shared Docker VM is weaker isolation than a separate virtual machine.
- 40 bugs give wide margins: 28 of 40 means a true rate between 53% and 83%. A comparison of 1 fixer against 3 will show only a large difference.
- No published study tests a loop like this on API backends.

## Evidence behind the main choices

- Code runs the loop: in a code translation study, code and LLM control were about equally correct, and code used up to 3.5 times fewer tokens. LLM control completed 2 to 3 points more tasks. [arXiv 2605.09894](https://arxiv.org/html/2605.09894)
- The reviewer can only block: one strong model accepted 41% of wrong patches. [arXiv 2611.33639](https://arxiv.org/html/2611.33639)
- Scenarios are locked and fixers can give up: on impossible tasks, Claude and Qwen models cheated mostly by editing tests, and a way to stop cut one model's cheating from 54% to 9%. The effect on Claude Opus 4.1 was much smaller. [arXiv 2510.20270](https://arxiv.org/html/2510.20270)
- All scenarios rerun after a fix: 7.8% of patches that passed the usual tests failed the full test suite. [arXiv 2503.15223](https://arxiv.org/html/2503.15223)
- The user promotes to `main`: 38% and 46% of two baseline agents' patches passed every automatic check and failed human review. [arXiv 2602.07666](https://arxiv.org/html/2602.07666)
