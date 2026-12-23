# Contributing

Bug reports, questions, small fixes and big ideas are all welcome. The project is young, so a report of where it broke on your backend is worth as much as code.

## Where help is useful

There is no task list yet. Try Teruji, get to know how it works, then say in [issue 1](https://github.com/terujihq/teruji/issues/1) what could be better and what you would like to build.

To run it on your own backend, you need a Dockerfile, PostgreSQL, an OpenAPI file and docs that say how the backend should behave.

For a bug fix, a doc fix or a new test, open a pull request directly. For a new feature, or a change to how fixes are proven, open an issue first, so that nobody writes code that does not fit.

## Set up

Follow "Set up" in the [README](README.md#set-up). Without Docker, runn or an API key you can still change most of the code and run most of the tests.

## Check your change

```sh
uv run ruff format .
uv run ruff check .
uv run pytest -m "not docker"   # no Docker, no API key, no cost
uv run pytest                   # needs Docker and runn, still no cost
```

CI runs all but the last. Run that one yourself if you touched `teruji/kit/`, `teruji/agents.py`, `teruji/agent/` or anything in `packs/`. No test calls a model: agents are played by `FakeAgents` in `tests/fakes.py`.

## Find your way around

| Path | Holds |
|---|---|
| `teruji/loop.py` | What happens next, decided from saved state |
| `teruji/fix.py` | How a fix is asked for, proven, reviewed and merged |
| `teruji/kit/` | Everything about Docker, PostgreSQL and HTTP |
| `teruji/agents.py`, `teruji/agent/` | The containers that agents run in |
| `teruji/pack.py`, `teruji/check.py` | Reading and checking packs |
| `teruji/suggest.py`, `teruji/discover.py` | Proposing new scenarios |
| `packs/blog/`, `targets/blog/` | The sample pack and app |
| `exam/` | Planted bugs, their graders and the score |

The [design document](docs/superpowers/specs/2026-12-22-autonomous-testing-framework-design.md) explains why it is built this way.

## Rules that keep the results honest

A change that breaks one of these needs a very good reason:

- Code decides. An agent may propose a fix or a scenario, or block a fix. It never decides that something passed.
- A fixer never sees the pack, the hidden scenarios or the git history of the app.
- The loop does not know about HTTP, Docker or databases. That belongs in the kit.
- `teruji` never imports the [profiler](https://github.com/terujihq/teruji-profiler). A pack is all that passes between them.
- A broken setup stops the run. It is never reported as a bug in the app.
- Expected results come from the docs of the app under test, never from its code.
- Do not change the framework or a pack to pass an exam bug you have read. Write new bugs instead.

## Change a pack

`teruji approve packs/blog --source targets/blog` checks every scenario against the app and locks the pack. A run refuses a pack that changed after its lock, so commit `pack.lock` with your change. Each rule needs an exact quote from the docs, at least 1 scenario and at least 2 hidden ones.

## Open a pull request

1. Fork the repository, or make a branch if you have access. Keep it to one change.
2. Add a test that fails without your change.
3. Write one-line commit messages that name the effect: "Stop a slow start from failing a good fix", not "Fix bug in kit".
4. Say in the pull request what changed, why, and how you checked it.

Using AI to write code is fine. You are the author: read it, understand it and run it before you ask someone to review it.

Contributions are licensed under the [MIT License](LICENSE), like the rest of the project. Everyone here follows the [code of conduct](CODE_OF_CONDUCT.md). Report security problems [in private](SECURITY.md).
