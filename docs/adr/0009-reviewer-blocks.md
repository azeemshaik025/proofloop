# 9. The reviewer can block a fix, never approve one

Date: 2026-12-22. Status: accepted.

## Context

LLMs are poor judges of patches. One strong model accepted 41% of wrong patches. [arXiv 2611.33639](https://arxiv.org/html/2611.33639)

## Decision

A fix that passed the proof goes to a reviewer: a separate LLM agent with no memory of the fixing. It sees the change, the rule, the evidence and how the responses changed. It can block the fix with a reason. It cannot approve a fix that failed the proof.

When several fixes pass, the smallest goes first. A blocked fix is dropped and the next one is reviewed.

## Consequences

A review can only make Teruji stricter. If every fix is blocked, the bug is parked with its patches and the reasons.
