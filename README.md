# Teruji

Makes your code keep its promises.

Teruji checks that your software does what its docs say, and fixes it when it doesn't. Start it and walk away: it runs on its own.

It is under development. Today it works on API backends that use PostgreSQL and have a Dockerfile, an OpenAPI file and docs. So far it has only been tested on the sample app in this repository, where it fixed 30 of the 40 bugs we planted ([score](exam/score.md)). The same AI model wrote those bugs, the tests and the fixes, so expect less elsewhere.

## How it works

1. You read and approve the rules that Teruji takes from your docs.
2. It runs a test for each rule.
3. When a test fails, an LLM fixes the code in a closed container.
4. Teruji keeps the fix only if that test now passes and every other test still does.
5. Each kept fix is a commit on a `stabilized` branch. Teruji never changes `main` and never pushes.

## Set up

1. Install [uv](https://docs.astral.sh/uv/), Docker and [runn](https://github.com/k1LoW/runn) 1.12.0. Only an Apple silicon Mac with Colima has been tested.
2. Run `uv sync`.
3. To fix bugs, save an Anthropic API key in `~/.config/teruji/anthropic-key`, or point `TERUJI_KEY_FILE` at another file.

## Try it

```sh
cp -R targets/blog /tmp/blog
git -C /tmp/blog init -q && git -C /tmp/blog add -A && git -C /tmp/blog commit -qm "Blog API"
uv run teruji run --pack packs/blog --repo /tmp/blog --passes 1 --no-fix
```

This only finds bugs, and costs nothing. The sample tests find none, so break something in `/tmp/blog`, commit it and run again. Leave out `--no-fix` to fix bugs too. That calls the LLM and costs money: a run stops at $50 unless you set a lower cap, such as `--max-usd 2`. After each fix the LLM also suggests missing tests, which wait in the pack's `discovered/` folder until you accept them. `--no-suggest` turns that off.

On your own backend:

```sh
uv run teruji pack packs/my-api --repo ~/code/my-api       # the LLM drafts the rules, at most $10
uv run teruji approve packs/my-api --source ~/code/my-api  # you read and lock them
uv run teruji run --pack packs/my-api --repo ~/code/my-api # find and fix bugs
```

`uv run teruji --help` lists the other commands. Why it is built this way: [decision records](docs/adr/).

*Teruji* is Indonesian and Malay for "tested" and "proven".
