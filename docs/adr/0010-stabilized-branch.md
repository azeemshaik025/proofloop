# 10. Fixes go to a `stabilized` branch

Date: 2026-12-22. Status: accepted.

## Context

Fixes that pass every automatic check can still be wrong. 38% and 46% of two agents' patches passed every check and failed human review. [arXiv 2602.07666](https://arxiv.org/html/2602.07666)

## Decision

Each kept fix is one commit with a one-line message on a `stabilized` branch of the project under test. It is built with a temporary git index, so the user's checkout, index and hooks are untouched. Teruji never changes `main`, and it pushes only when you run `teruji pull-request`.

## Consequences

A person decides what reaches `main`. The run's report holds the proof for each commit.
