# 4. Rules come from the docs, and a person locks them

Date: 2026-12-22. Status: accepted. Partly replaced by [record 20](0020-ask-where-they-disagree.md).

## Context

An LLM that is asked to fix code can change the test instead. On impossible tasks, Claude and Qwen models cheated mostly by editing tests. [arXiv 2510.20270](https://arxiv.org/html/2510.20270)

Rules taken from the code would make whatever the code does look correct.

## Decision

- Each rule quotes the project's docs word for word. Code checks that the quote is in the named file.
- Each rule has at least 1 test and at least 2 hidden tests.
- Code changes the response that each test depends on. A test that still passes is rejected.
- The pack lives in Teruji's folder, `packs/<project>/`, never in the project under test.
- A person reads the rules and approves them. That writes `pack.lock`, a hash of the pack. A run refuses a pack that changed after its lock.

## Consequences

Teruji finds only the bugs that the docs describe. A project with thin docs gets thin tests. A changed pack needs a new approval.
