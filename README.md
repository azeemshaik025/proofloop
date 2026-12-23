# Teruji

Makes your code keep its promises.

Teruji tests what your app promises, fixes what's broken, revalidates the fix and keeps the promise.

For example:

| Your docs say | What the app did | After the fix |
|---|---|---|
| Only its author and editors can see a draft. | Another user opens it and reads it all. | Everyone else gets "not found" instead. |

Promises come from your docs. An AI drafts them, and you approve them.

## It doesn't stop at the fix

| Step | What happens |
|---|---|
| 1. Test | Every promise your app makes gets tested. |
| 2. Fix | What's broken is fixed on a separate branch. |
| 3. Revalidate | Every test runs again, the hidden ones too. |
| 4. Discover | It looks for what else could break nearby. |

[How a fix is proven](docs/proof.md)

Your `main` is never changed, nothing is pushed, and new tests join only if you choose them.

The fixes and the new tests are written by an AI model from Anthropic, with your own API key. Plain code, not the AI, decides whether a fix passes. Finding bugs uses no AI and sends nothing.

## Try it

> [!NOTE]
> Works with API backends for now. More is on the way.

You need [uv](https://docs.astral.sh/uv/), git and a running Docker. This one command copies our sample blog app, plants a bug that lets anyone read a draft, and looks for it. It takes a few minutes, costs nothing and needs no API key. We've only tried it on a Mac with Apple silicon and Colima.

```sh
uvx --from git+https://github.com/terujihq/teruji teruji try
```

You get a report of the broken promises and the tests that failed.

To see the whole loop, with the fix and the search for new tests, save an Anthropic API key in `~/.config/teruji/anthropic-key` and add `--fix`. It stops at $2.

## Use it on your own app

It has to be an API backend with PostgreSQL, a Dockerfile, an OpenAPI file, and docs that say how it should behave. If it needs Redis or another service to run, it won't work yet.

```sh
# Get Teruji
git clone https://github.com/terujihq/teruji
cd teruji
uv sync

# Draft promises and tests from your docs
uv run teruji pack packs/my-api --repo ~/code/my-api

# Read them, and say yes
uv run teruji approve packs/my-api --source ~/code/my-api

# Find the bugs and fix them
uv run teruji run --pack packs/my-api --repo ~/code/my-api
```

`teruji pack` writes the promises and tests as plain YAML files. You can change them, and then approve them again.

## Questions

| Question | Answer |
|---|---|
| What does it cost? | Finding bugs is free. Drafting promises stops at $10, and fixing at $50. Change it with `--max-usd`. |
| Can it touch my real data? | No. It runs a copy of your app, with a new database and no internet once it's built. |
| Where does my code go? | Finding bugs sends nothing. Drafting promises and fixing bugs send code to Anthropic, never to us. |
| Which languages work? | It talks to your app over HTTP, so any language should work. We've only tried Python. |
| Does it use my own tests? | No. It writes its own tests from your docs, and runs them on a copy of your app. |
| Can't the AI just change the tests? | No. The tests live outside your app, and the AI writing a fix never sees the hidden ones. [How a fix is proven](docs/proof.md) |
| What if a promise is wrong? | Teruji can tell you so. Then the code stays as it is, and you decide what to do. |
| How good is it? | We measured it only on our own small app, with bugs we planted. Expect less on yours. [All results](exam/score.md) |

## What's next

- Promises written by your own coding agent
- A custom API provider for inference
- A score for your project after every run

## Help

Did it break on your app? [Tell us](https://github.com/terujihq/teruji/issues/new/choose). To change something yourself, read [how to contribute](CONTRIBUTING.md) and [why it's built this way](docs/adr/).

*Teruji* means "tested" in Indonesian and Malay.
