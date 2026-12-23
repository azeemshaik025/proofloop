# Teruji

Finds bugs in your software, fixes them, and proves each fix before keeping it. It runs unattended.

One idea decides the design: AI proposes, code proves. Agents write the fixes, but plain code decides what is broken and what counts as fixed.

> [!NOTE]
> Teruji is under development. It currently supports API-based backends: HTTP APIs with PostgreSQL and an OpenAPI file. Support for other kinds of projects, including frontends, is planned.

The loop itself is not tied to APIs. Everything about running and checking one kind of project lives in a kit, and the API kit is the first one.

So far it has only been tested on the sample blog app in this repository.

## How it works

You give it a repository and a pack: rules quoted from the project's docs, and scenarios that test them. Then it repeats these steps until every scenario passes or its bug is parked.

1. Find: run each scenario on a fresh database and a fresh app process.
2. Confirm: run a failure again, to tell "always" from "sometimes".
3. Fix: an agent in a closed container changes the code.
4. Prove: the bug fails on the old code and passes on the new code, every other scenario still passes, and so do hidden scenarios that the agent never sees.
5. Review: a second agent can block the fix. It cannot approve one that failed the proof.
6. Merge: one commit on a `stabilized` branch in the repository under test. It never touches `main` and never pushes.

After the last fix, another agent suggests scenarios that are missing around each fix. They wait in the pack's `discovered/` folder until a person accepts them. This step is new and has not finished a run with a real model yet.

The full design, with the reasons and sources, is in [the design document](docs/superpowers/specs/2026-12-22-autonomous-testing-framework-design.md).

## Results so far

40 bugs planted one at a time in the blog app, plus 30 copies with harmless changes, each run 3 times:

| Score | Result | Pass mark |
|---|---|---|
| Found | 30 of 40 | 32 |
| Truly fixed | 30 of 40 | 24 |
| False alarms | 0 of 30 | at most 1 |
| Wrong fixes | 0 of 40 | at most 2 |

A fixed bug cost about $0.23. The same AI model wrote the bugs, the scenarios, the graders and the fixes, and the app has about 1,200 lines, so expect lower scores elsewhere. Details are in [exam/score.md](exam/score.md).

## Set up

It has only been run on an Apple silicon Mac with Colima.

1. Install [uv](https://docs.astral.sh/uv/) and Docker.
2. Install [runn](https://github.com/k1LoW/runn) 1.12.0 and put it on your `PATH`. For `teruji discover`, also run `uv tool install schemathesis==4.36.1`.
3. Run `uv sync`.
4. Save an Anthropic API key in `~/.config/teruji/anthropic-key`, or set `TERUJI_KEY_FILE` to another file. Only fixing and suggesting need it.

## Try it

Find bugs without AI, at no cost. The sample app has to be in a git repository of its own:

```sh
cp -R targets/blog /tmp/blog
git -C /tmp/blog init -q && git -C /tmp/blog add -A && git -C /tmp/blog commit -qm "Blog API"
uv run teruji run --pack packs/blog --repo /tmp/blog --passes 1 --no-fix
```

The app has no known bugs that the pack finds, so this ends with 0 bugs. Break something in `/tmp/blog`, commit it, and run it again. Leave out `--no-fix` to have it fixed. That spends money: `--max-usd 2` sets a limit.

## Test your own backend

It needs PostgreSQL, and docs that say how it should behave.

1. Have its pack written by the [profiler](https://github.com/terujihq/teruji-profiler). It first says, for free, whether your project can be tested. If there is no Dockerfile or OpenAPI 3 file, it writes one into the pack.
2. Read the rules and lock the pack. The profiler prints this command with the right `--source`:

   ```sh
   uv run teruji approve packs/my-api --source <folder>
   ```

3. Run it. `--no-fix` only finds bugs, and costs nothing:

   ```sh
   uv run teruji run --pack packs/my-api --repo ~/code/my-api --no-fix
   ```

## Commands

| Command | Does |
|---|---|
| `teruji approve` | Checks a pack, shows it, and locks it. A run needs a locked pack |
| `teruji run` | Runs the loop |
| `teruji report` | Prints the report of a run |
| `teruji discover` | Proposes scenarios with Schemathesis |
| `teruji exam` | Scores the framework on planted bugs |

## Contribute

[CONTRIBUTING.md](CONTRIBUTING.md) says where help is useful, how to run the tests and which rules keep the results honest.

## Licence

[MIT](LICENSE). The sample app is based on [realworld-django-ninja](https://github.com/c4ffein/realworld-django-ninja), also MIT. Its licence and the changes to it are in `targets/`.
