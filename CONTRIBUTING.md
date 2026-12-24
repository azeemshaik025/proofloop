# Contributing

A report of where Teruji broke on your backend is worth as much as code. Say what you would change or build by [opening an issue](https://github.com/terujihq/teruji/issues/new/choose).

Open a pull request directly for a bug fix, a doc fix or a test. For a new feature, or a change to how fixes are proven, open an issue first.

## Check your change

```sh
git clone https://github.com/terujihq/teruji
cd teruji
uv run ruff format .
uv run ruff check .
uv run pytest -m "not docker"   # no Docker, no API key, no cost
uv run pytest                   # needs Docker, still no cost
```

CI runs all but the last. The last also needs runn, which every `teruji` command but `report` fetches. Run that one yourself if you touched `teruji/kit/`, `teruji/agents.py`, `teruji/agent/` or `packs/`. No test calls a model.

Why it is built this way is in the [decision records](docs/adr/). A change to one of those decisions needs a new record.

## Rules that keep the results honest

A pack is the folder with your promises and their tests. In its files, a promise is a `rule` and a test is a `scenario`.

- Code decides. [The model](README.md#what-it-costs-and-where-your-code-goes) may propose a fix or a test, or block a fix. It never decides that something passed.
- The session that fixes a bug never sees the pack's files, the hidden tests or the app's git history.
- The loop (`teruji/loop.py`) does not know about HTTP, Docker or databases. That belongs in the kit (`teruji/kit/`).
- A broken setup stops the run. It is never reported as a bug in the app.
- Expected results come from the docs of the app under test, never from its code.
- Do not change Teruji or a pack to pass an exam bug you have read. Write new bugs instead.

## Change a pack

`teruji approve packs/blog --source targets/blog` locks the pack, and a run refuses a pack that changed after its lock, so commit `pack.lock` with your change. Each promise quotes the docs word for word, and needs at least 1 test and 2 hidden ones.

## Open a pull request

Fork the repository, make your change there, and open a pull request. Keep it to one change, with a test that fails without it. Write one-line commit messages that name the effect. If a coding agent wrote the code, read it and run it before you ask for a review.

Contributions are licensed under the [MIT License](LICENSE). Everyone here follows the [code of conduct](CODE_OF_CONDUCT.md). Report security problems [in private](SECURITY.md).
