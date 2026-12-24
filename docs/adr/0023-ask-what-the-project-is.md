# 23. Ask the person once what their project is

Date: 2026-12-24. Status: accepted.

## Context

`teruji profile look` works out what a project is from its files, and that can be wrong. Only the person knows.

## Decision

`look` says what it sees and why, and asks whether that is right. The one who runs it is mostly the person's coding agent, so the text tells the agent to show the question, to wait, and to write nothing before the answer. `look` itself waits for nothing: some agents run commands in a terminal of their own, where a question would wait for ever, or the agent would answer it.

The agent then runs `look` again with the answer, such as `--kind api-backend`. Teruji tests only the API of a project, so every project with an API is an `api-backend`, whatever else it has. For any other kind, `look` says that Teruji cannot test it yet, and stops.

The profile keeps the answer as `kind` in its `app.yaml`, so `check` and `run` ask nobody. This replaces the sentence about the kind in [record 16](0016-stop-before-spending.md).

## Consequences

Each new profile costs the person one answer, even where the code leaves no doubt. That is on purpose: simple first. If users feel it as friction, the question goes, and `look` prints the first lines of `app.yaml` at once. What goes with it: `question` and its `if` in `teruji/profile/cli.py`, their tests, and the sentences about it in step 1 of the skill.
