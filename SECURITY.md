# Security

Please do not open an issue for a security problem. Email the maintainer, at the address on their commits, with what you did and what happened.

The latest commit on `main` is the only supported version.

## What counts

The framework runs code that agents write, so these are the promises to break:

- An agent's container reaches only the model API, and never sees the API key.
- An agent changes only the folders that the pack allows.
- The app under test has no internet access.
- A run never touches `main` in the repository under test, and never pushes.

## Known limits

- Agents and apps run in containers on your Docker machine. That is weaker than a separate virtual machine, so do not point the framework at code you would not run yourself.
- Evidence in `state/` holds full requests and responses, including the test users' tokens. Look through it before you share it.
