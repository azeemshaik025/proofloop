# Stage 1: find bugs without AI

**Goal:** `teruji run` finds a planted bug in the blog app, labels it "always" or "sometimes", parks it with evidence, and resumes after a crash.

**Architecture:** `teruji/loop.py` decides what to do next from SQLite and never mentions HTTP. `teruji/kit/` builds the app, runs one scenario cleanly and returns a verdict. A pack in `packs/blog/` holds everything specific to the app in `targets/blog/`.

**Stack:** Python 3.13, uv, psycopg, PyYAML, pytest, Docker, PostgreSQL 17, runn 1.12.0.

**Spec:** `docs/superpowers/specs/2026-12-22-autonomous-testing-framework-design.md`

## Global constraints

- The loop imports nothing from Docker, PostgreSQL or HTTP code.
- Every step is saved before the next one starts.
- A scenario is settled after 5 clean passes on the current commit, or when parked.
- All validators are code. One failure fails the run.
- Only containers, networks and databases whose names start with `teruji-` are created or removed.
- Nothing is pushed.

## Trial results

Measured on this Mac on 2026-12-22.

| Question | Result | Decision |
|---|---|---|
| Database reset under 0.5 s | 65 to 110 ms | Template databases |
| One clean run | 0.64 s alone, 1.9 s for six at once | Six runs in parallel |
| runn reports expected and actual values | Yes, for status, body and rows | runn, not Hurl |
| runn checks responses against OpenAPI 3.1 | Yes | Use it for the API spec validator |

## Changes from the spec

- The kit builds the repository's `Dockerfile` and starts the container itself. It does not use Docker Compose, because the kit already supplies PostgreSQL. A repository that needs other services will need Compose.
- After a failure the kit saves the table contents to the evidence folder and drops the database. The spec keeps the database itself.
- Scenario files leave out the `runners` section. The kit adds it, so there is less to review in each file.

## Review focus

Inputs the spec implies but does not name, each pinned by a test in the task shown.

1. The app starts but answers nothing: report a setup failure, never an app bug (task 3).
2. The app returns something that is not JSON, or an empty body: record it and carry on (task 2).
3. Two scenarios fail from one cause: each gets its own bug, and neither blocks the other (task 5).
4. The process dies between a clean run and its database write: that run repeats, finished ones do not (task 5).
5. A pack file changes after approval: the run refuses to start and names the file (task 4).

## Tasks

### 1. The target app

- Create `targets/blog/` from `c4ffein/realworld-django-ninja` at `33b88f1`, without its tests, frontends, history and upstream names. The licence goes to `targets/blog.LICENSE`.
- Fix the bugs it already has, so the baseline is clean. List each one in `targets/blog.CHANGES.md`.
- Add article status (`draft`, `published`), publish and unpublish, a drafts list, and an editor role.
- Write the rules in `docs/api.md` and `docs/openapi.yml` inside the target.
- Test: the app migrates, starts and answers every documented endpoint.

### 2. The recording proxy and `race`

- `teruji/kit/proxy.py`: `Proxy(upstream_port, fingerprint, tamper=None)` with `.port`, `.records`, `start()`, `stop()`.
- Each record has the step name, method, path, both bodies, status, whether it came from `race`, and whether a rejected request changed the database.
- `teruji/kit/race.py`: `race -n N METHOD URL [--token T] [--json BODY]` prints the statuses and bodies as JSON.
- Tests: forwards bodies and headers, survives a non-JSON and an empty response, flags a rejected request that wrote a row, skips that check during `race`, tampers only with the named step.

### 3. The backend kit

- `teruji/kit/__init__.py`: `Kit(pack, workers)`, `build(src) -> Build`, `run(scenario, build, out, tamper=None) -> Result`, `cleanup(build)`, `close()`.
- `Result(verdict, failures, seconds, evidence)` where each failure is `{validator, message}`.
- Raises `SetupError` when Docker or PostgreSQL is unavailable, and `AppWontStart` when the image, migration, seed or health check fails.
- Tests against the real app: a passing scenario, one failure per validator, `AppWontStart` for broken code, `SetupError` when the database is gone, and no `teruji-` containers left behind.

### 4. The pack

- `teruji/pack.py`: `Pack.load(dir)`, `.scenarios`, `.hidden`, `.problems()`, `.lock()`, `.check_lock()`.
- `problems()` reports a missing quote, a rule with no scenario or fewer than two hidden variants, an unknown rule id, a missing `proof` step, and any `exec` step other than `race`.
- `packs/blog/` written by hand for the rules in the target's docs.
- Tests: each problem is reported, a changed file is named, tampering is noticed by every scenario.

### 5. The loop

- `teruji/store.py`: tables `runs`, `results`, `bugs`, `attempts`, `events`.
- `teruji/loop.py`: `Loop(store, run_id, kit, repo, pack, settings)`, `.step()` does one unit of work, `.run()` repeats it until settled, capped or stopped.
- `teruji/labels.py`: `passes_needed(rate)`.
- `teruji/repo.py`: `export(commit, dir)`, `commit_dir(parent, dir, message)`, `changed_paths(parent, dir)`, using a temporary index so the user's checkout is untouched.
- Tests with a fake kit: pick order, always and sometimes labels, too rare to prove, parking, both caps, a setup failure stopping the run, and a kill at every step followed by a resume.

### 6. Command line and proof that it works

- `teruji/cli.py`: `run`, `report`, `approve`.
- Plant 5 bugs in copies of the target and confirm that each is found and that the clean app raises none.
- Schemathesis: count the planted bugs it finds and check that one seed replays the same run.
