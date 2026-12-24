# Security

Please do not open an issue for a security problem. Email terujihq@proton.me with what you did and what happened.

The latest commit on `main` is the only supported version.

## What counts

Teruji runs code that [the model](README.md#what-it-costs-and-where-your-code-goes) writes, so these are the promises to break:

- The container that the model works in reaches only the model's API, and never sees the API key.
- A fix changes only the folders listed under `source` in the pack's `app.yaml`.
- The app under test has no internet access while it runs.
- A run never touches `main` in the repository under test, and never pushes.
- `teruji pull-request` pushes only the fixes of one run, and only after your yes.

## Known limits

- Agents and apps run in containers on your Docker machine. That is weaker than a separate virtual machine, so do not point Teruji at code you would not run yourself. If somebody else wrote the profile, only use it if you trust them. It says how your app is built and started.
- Your app's image is built from its Dockerfile with internet access, like any `docker build`.
- Saved runs, in `~/.teruji/<project>/runs`, hold full requests and responses, including the test users' tokens. Look through them before you share them.
