# Teruji

Makes your code keep its promises.

Teruji tests what your app promises, and an AI fixes what's broken. This is a real run on our sample app, with a bug we planted:

| A promise | A test | A fix |
|---|---|---|
| "Only its author and editors can see a draft." | Bob opens Alice's draft. He can read it, so the test fails. | An AI changes one line. Bob gets a 404. |

All 121 tests pass now. 6 of them were kept secret from the AI, to catch cheating. It took 5 minutes and cost $0.32. The fix waits on a branch called `stabilized` until you merge it. Your `main` is never changed, and nothing is pushed. [How a fix is proven](https://teruji.dev/how-a-fix-is-proven/)

## Set up

You need Docker, [uv](https://docs.astral.sh/uv/) (it installs Python for you) and [runn](https://github.com/k1LoW/runn) 1.12.0 (it runs the tests). We've only tried it on a Mac with Apple silicon and Colima.

```sh
git clone https://github.com/terujihq/teruji
cd teruji
uv sync
```

## Try it

> [!NOTE]
> Works with API backends for now. More is on the way.

Break a copy of our sample app and watch the bug get found. It takes a few minutes, costs nothing and needs no API key.

```sh
# Copy the sample app
cp -R targets/blog /tmp/blog
git -C /tmp/blog init -q
git -C /tmp/blog add -A
git -C /tmp/blog commit -qm "Blog API"

# Break it: now anyone can read a draft
perl -pi -e 's/visible_to\(request\.user\)/all()/' /tmp/blog/apps/articles/api.py
git -C /tmp/blog commit -qam "Let anyone read a draft"

# Find the bug
uv run teruji run --pack packs/blog --repo /tmp/blog --passes 1 --no-fix
```

You get a report of the broken promises and the tests that failed.

To have the bug fixed too, save an Anthropic API key in `~/.config/teruji/anthropic-key` and run the last line without `--no-fix`.

## Use it on your own app

It has to be an API backend with PostgreSQL, a Dockerfile, an OpenAPI file, and docs that say how it should behave. If it needs Redis or another service to run, it won't work yet.

```sh
# An AI drafts promises and tests from your docs
uv run teruji pack packs/my-api --repo ~/code/my-api

# You read them, and say yes
uv run teruji approve packs/my-api --source ~/code/my-api

# Find the bugs and fix them
uv run teruji run --pack packs/my-api --repo ~/code/my-api
```

This makes a pack: a folder of plain YAML files. You can change them, and then approve them again. Each promise quotes your docs, like this one from [our sample app](packs/blog/rules.yaml):

```yaml
draft-private:
  source: docs/api.md
  quote: Only its author and editors can see a draft.
    For anyone else, every request about it returns 404.
```

Each promise has tests. [This one](packs/blog/scenarios/draft-private--another-user.yml) is Bob opening Alice's draft.

## Questions

| Question | Answer |
|---|---|
| What does it cost? | Once you have a pack, finding bugs is free. Drafting one stops at $10, and a run that fixes bugs stops at $50. Change that with `--max-usd`. |
| Can it touch my real data? | No. It runs a copy of your app with a new database and no internet. Only building its image can download packages. |
| Where does my code go? | What the AI reads goes to Anthropic. Finding bugs uses no AI. We never receive any of it. |
| Which languages work? | It talks to your app over HTTP, so the language shouldn't matter. We've only tried Python. |
| Does it use my own tests? | No, it writes and runs its own. |
| What if a promise is wrong? | The AI can say so. Then the code stays as it is, and you decide. |
| How good is it? | We planted 40 bugs, and it fixed 30, with no wrong fixes and no false alarms. But it was our own small app, and the same AI wrote the bugs, so expect less on yours. [All results](exam/score.md) |

## What's next

- Promises written by your own coding agent, which asks you when something is unclear
- OpenAI and OpenRouter keys
- A score for how well your app is tested
- Background jobs, then websites

## Help

Did it break on your app? [Tell us](https://github.com/terujihq/teruji/issues/new/choose). To change something yourself, read [how to contribute](CONTRIBUTING.md) and [why it's built this way](docs/adr/).

*Teruji* means "tested" in Indonesian and Malay.
