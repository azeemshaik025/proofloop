# 7. Fix in a closed container

Date: 2026-12-22. Status: accepted.

## Context

A fixer that can see the tests, the git history or the internet can look up the expected answer instead of fixing the bug.

## Decision

Each fixer is an LLM agent, run with the Claude Agent SDK in its own Docker container.

| It gets | It cannot |
|---|---|
| A copy of the code without git history | See the pack, the hidden tests or the git history |
| The rule, its quote, and the failing test's requests, responses, logs and database rows | Change files outside the source paths in the pack |
| A way to run the failing test on its change | Reach any address except the model API |

For a bug that only a hidden test found, the fixer gets the rule and its quote, and none of the failing test's data. See [record 14](0014-last-search.md).

It can also answer "cannot fix" or "the rule looks wrong".

A proxy is the container's only way out. It adds the API key, so the key never enters the container. All LLM calls go through `teruji/agents.py`, so another SDK can replace this one.

## Consequences

Tests check from inside the container that the internet, the pack, the git history and other files cannot be reached. Containers share one Docker VM, which is weaker than a separate virtual machine. See [SECURITY.md](../../SECURITY.md).
