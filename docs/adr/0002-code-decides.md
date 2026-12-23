# 2. Code decides what passed

Date: 2026-12-22. Status: accepted.

## Context

An LLM can write a fix or a test, and it can also be wrong about whether something works.

## Decision

An LLM may propose a fix, propose a test, or give a reason to block a fix. Only plain code decides whether a test passed, whether a fix is kept, and what runs next.

## Consequences

Every check gives the same answer when it runs again. The loop is ordinary Python, not an agent.

In a code translation study, a loop run by code and a loop run by an LLM were about equally correct, and the code used up to 3.5 times fewer tokens. The LLM completed 2 to 3 points more tasks. [arXiv 2605.09894](https://arxiv.org/html/2605.09894)
