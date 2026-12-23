# 19. The person's own coding agent writes the promises

Date: 2026-12-24. Status: accepted.

## Context

Most developers already work with a coding agent, on a plan they pay for. A built-in AI that writes promises costs them a second time, and they cannot steer it.

## Decision

Teruji ships a skill, `skills/teruji-profile`, and a Claude Code plugin. The person's agent follows the skill:

1. It runs `look`, and stops if the project cannot be tested.
2. It chooses the parts of the docs that say how the app must behave, by what is most at stake, and tells the person what it chose and what it left out. A project without docs gets one question instead ([record 20](0020-ask-where-they-disagree.md)).
3. It writes the promises from the docs alone, before it opens the code.
4. It makes the tests run, and adds tests for input that could break a promise, until `check` has nothing left.
5. It asks the person where the docs and the app disagree ([record 20](0020-ask-where-they-disagree.md)).

No command the skill needs uses AI. The profile lives outside the project, so Teruji's AI, which later fixes bugs, never sees the hidden tests. The agent that wrote them knows them, so a new session should fix the bugs.

## Consequences

The profiler does not control which model writes the promises, or what that agent sends where. `check` is the same for every writer.

Two agent runs on our own sample app, each with 10 planted bugs and 10 harmless copies, raised no false alarms. Round 1, with an earlier text of the skill and Claude Sonnet 5.5, caught 8 of 10 by the count agreed before it, or 9 by the count used in round 2. Round 2, with the text before the five-question limit and Claude Opus 5.6, caught 10 of 10. Both the text and the model changed, so the runs don't show which one made the difference. Since round 2, the way it asks has changed, along with the command names. Only the message to the person was tried again, with Claude Sonnet on one invented list of 12 disagreements: its first text passed 4 of 5 tries, the corrected one 4 of 4. It hasn't been tried on anyone else's project.
