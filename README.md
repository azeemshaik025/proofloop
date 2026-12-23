# Teruji

> [!WARNING]
> Works with API backends for now. More is on the way.

Makes your code keep its promises.

You decide what your software promises. Teruji tests every promise, and fixes what it finds broken. An AI writes each fix, but Teruji keeps it only if it passes every test, including tests that AI never saw.

Teruji has only been tested on our own sample app, where it found and fixed 30 of 40 bugs we planted, with no wrong fixes and no false alarms on 30 copies without a bug ([score](exam/score.md)). It finds only what a promise covers, and the same AI model wrote those bugs, the tests and the fixes, so expect less on other projects.

## How it works

1. You decide the promises.
2. Teruji tests each promise on a fresh copy of your app, with its own test database. From here it runs on its own.
3. When a test fails, an AI fixes the code in a closed container. Teruji commits each fix it keeps to a separate branch, `stabilized`.
4. You decide what reaches `main`. Teruji never changes `main` and never pushes.

If a promise looks wrong rather than the code, the AI can say so, and Teruji sets the bug aside for you instead of forcing a fix. Teruji runs its own tests, not your existing test suite.

## Set up

1. Install [uv](https://docs.astral.sh/uv/), Docker and [runn](https://github.com/k1LoW/runn) 1.12.0. Only an Apple silicon Mac with Colima has been tested.
2. Run `uv sync`.
3. To write promises or fix bugs, save an Anthropic API key in `~/.config/teruji/anthropic-key`, or point `TERUJI_KEY_FILE` at another file. Writing promises and fixing bugs send your code to Anthropic's API. Finding bugs sends nothing. Teruji runs on your own computer, and we never receive your code or your results.

## Try it

```sh
cp -R targets/blog /tmp/blog
git -C /tmp/blog init -q && git -C /tmp/blog add -A && git -C /tmp/blog commit -qm "Blog API"
perl -pi -e 's/visible_to\(request\.user\)/all()/' /tmp/blog/apps/articles/api.py
git -C /tmp/blog commit -qam "Let anyone read a draft"
uv run teruji run --pack packs/blog --repo /tmp/blog --passes 1 --no-fix
```

The `perl` line plants a bug: anyone can now open another user's draft. Teruji reports it once for each test it breaks, because the sample app's docs promise that only a draft's author and editors can see it. This takes a few minutes. This only finds bugs, and costs nothing. Leave out `--no-fix` to fix bugs too. Fixing calls an AI and costs money: a run stops at $50 unless you set a lower cap, such as `--max-usd 2`. After each fix the AI also suggests missing tests, which wait in `packs/blog/discovered/` until you accept them. `--no-suggest` turns that off.

On your own backend, which needs PostgreSQL, a Dockerfile, an OpenAPI file and docs:

```sh
uv run teruji pack packs/my-api --repo ~/code/my-api       # write the promises and tests from your docs, costs up to $10
uv run teruji approve packs/my-api --source ~/code/my-api  # you read them and decide
uv run teruji run --pack packs/my-api --repo ~/code/my-api # find and fix bugs
```

`uv run teruji --help` lists the other commands. Why it is built this way: [decision records](docs/adr/).

*Teruji* is Indonesian and Malay for "tested" and "proven".
