# Security

Please do not open an issue for a security problem. Email terujihq@proton.me with what you did and what happened.

The latest commit on `main` is the only supported version.

## What counts

Teruji runs code that an AI writes, so these are the promises to break:

- The AI's container reaches only Anthropic's API, and never sees the API key.
- A fix changes only the folders listed under `source` in the pack's `app.yaml`.
- The app under test has no internet access while it runs.
- A run never touches `main` in the repository under test, and never pushes.

## Known limits

- Agents and apps run in containers on your Docker machine. That is weaker than a separate virtual machine, so do not point Teruji at code you would not run yourself.
- Your app's image is built from its Dockerfile with internet access, like any `docker build`.
- Evidence in `state/` holds full requests and responses, including the test users' tokens. Look through it before you share it.
