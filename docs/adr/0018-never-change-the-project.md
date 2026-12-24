# 18. Never change the project

Date: 2026-12-24. Status: accepted.

## Context

The profiler runs on someone else's code.

## Decision

It reads one commit, the last one unless `--ref` names another, from an exported copy. The skill keeps a profile in `~/.teruji/<project>`, outside the project. `check` accepts any folder, also one inside the project. A missing Dockerfile or OpenAPI file is written beside the profile's `app.yaml`, never into the project, and `teruji approve` names the files that an AI wrote for it. `teruji profile write` writes into a new pack folder, and refuses one that is not empty unless it resumes.

An OpenAPI file written from the code is never the source of a promise. Promises come from the docs.

`look` skips `.env` files and links. The AI of `write` gets a copy without files such as `.env` and `.env.production`, and `write` prints which ones it held back. In the sessions that write a fix, review it and suggest tests, such files look empty. Files such as `.env.example` stay, because they say what the app needs.

## Consequences

A secret committed in a file with another name still reaches the AI. The app itself is built from the full project, so it works as before, but the AI cannot fix a bug whose cause is in a file that it cannot read. What the person's own agent reads is up to that agent ([record 19](0019-own-agent-writes.md)).
