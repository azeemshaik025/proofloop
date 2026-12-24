# Teruji

Makes your code keep its promises.

Tests what your app promises, fixes and revalidates the broken pieces, and keeps the promise.

Teruji is an open-source command-line tool. It tests your API backend against the README and docs in your repository. Where the two disagree, you decide which one is right, and Teruji tests that from then on.

| Your docs say | What the app did | After the fix |
|---|---|---|
| Only its author and editors can see a draft. | Another user opens it and reads it all. | Everyone else gets "not found" instead. |

Your own coding agent writes tests for such promises. Then Teruji takes up to four steps:

| Step | What happens |
|---|---|
| 1. Test | The tests run on your app in Docker, with a new database. |
| 2. Fix | [The model](#what-it-costs-and-where-your-code-goes) tries to fix what is broken. |
| 3. Revalidate | Plain code decides. The fixed app must pass the tests, and also extra tests that the model didn't see when it wrote the fix. |
| 4. Discover | The model suggests new tests around each fix. |

The fixes are commits on a separate branch. Nothing is pushed unless you ask for it. You choose which fixes you merge, and which new tests join. [How it works](https://teruji.dev/docs/how-it-works)

## Try it

You need [uv](https://docs.astral.sh/uv/), git and a running Docker. We've tried it on a Mac, and only the sample app on Linux. Windows is untried.

```sh
uvx --from git+https://github.com/terujihq/teruji teruji try
```

This copies our sample blog app, plants a bug that breaks two promises, and finds both. It takes a few minutes, costs nothing and needs no API key. Its report, shortened:

```text
2 promises are broken. 5 tests failed.

- draft-private--another-user: status should be 404, but is 200
```

To see the fix too, [save an API key](https://teruji.dev/docs/#3-fix-them) and add `--fix`. [Our run](https://teruji.dev/docs/how-it-works#a-fix-from-our-own-run) cost $0.83.

## Use it on your own app

It works today with API backends that use PostgreSQL. An app that also needs another service, such as a cache, doesn't work yet. Your app must be in git, with its README or docs in the same repository. We've only tried Python. [Limits](https://teruji.dev/docs/limits#what-works-today)

To see whether your project fits, run this there. It changes nothing:

```sh
uvx --from git+https://github.com/terujihq/teruji teruji profile look .
```

Then paste this in your coding agent, in your project:

```text
Write a Teruji profile for this project.
Run `uvx --from git+https://github.com/terujihq/teruji teruji profile guide`
and follow all of what it prints.
```

Read [what it prints](https://github.com/terujihq/teruji/blob/main/skills/teruji-profile/SKILL.md) first. The [profile](https://teruji.dev/docs/how-it-works#a-promise) holds your promises and their tests, outside your project. If your docs are long, your agent takes only the parts where the most is at stake. For part of our sample app's docs, this took about 45 minutes.

Then your agent gives you the command that finds the bugs. With `--fix`, it also fixes what it can. [Read the docs](https://teruji.dev/docs/)

## What it costs, and where your code goes

The model writes the fixes, reviews them and suggests new tests. It doesn't run on your computer.

| Step | What it costs | Where your code goes |
|---|---|---|
| Your agent writes the tests | What your agent costs you | To the company behind it |
| Teruji finds the bugs | Nothing | Nowhere |
| The model writes fixes, if you want | You pay for the model, with your own API key | To the company that runs it. The model can read [almost every file in the commit that you test](https://teruji.dev/docs/limits#where-your-code-goes) |

Teruji stops a run when the cost it has counted reaches $50, or your own limit. A run [can still cost more](https://teruji.dev/docs/limits#what-it-can-cost).

Teruji itself is free, and sends nothing to us.

## How well it works

On our small sample app, it found and fixed 30 of 40 planted bugs, and raised no false alarm on 30 harmless changes. Expect less on yours. [All results](https://github.com/terujihq/teruji/blob/main/exam/score.md)

Next: web frontends.

## Help

Did it break on your app? [Tell us](https://github.com/terujihq/teruji/issues/new/choose), or [help to fix it](https://github.com/terujihq/teruji/blob/main/CONTRIBUTING.md).

Teruji has an [MIT license](https://github.com/terujihq/teruji/blob/main/LICENSE). Its name means "tested" in Indonesian and Malay.
