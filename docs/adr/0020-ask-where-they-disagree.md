# 20. Ask a person only where docs and app disagree

Date: 2026-12-24. Status: accepted.

## Context

A person will not read hundreds of promises. Where the docs and the app agree, there is nothing to decide.

## Decision

`teruji profile check` lists the promises whose tests fail on the app. A person answers at most 5 questions before a run, in one message and in one line, such as "1A 2B". The agent keeps the most serious: someone sees or changes what is not theirs, data is lost or wrong, money, then what most users do every day. After a finished run, there can be up to 5 more. Code refuses a sixth answer, but it can't see the chat.

For each question, the person gets one example in a customer's words and two choices: A, the docs are right and the app has a bug, or B, the app is right and the docs are out of date. `teruji profile answer` keeps the question as the person saw it and their reply word for word. After A, the promise stays, and its failing tests are a confirmed bug. After B, the promise from the old docs is left out of the pack, and what is right today becomes a promise of its own, with the person as its source. `teruji profile promise` keeps what the app must do in the person's own words, where no page says it. If the app breaks such a promise, nobody is asked again: it counts as a bug.

A promise whose failing tests all got a server error, or no answer in time, in a proof step, after the setup steps worked, counts as a bug without a question. If only some of its tests got one, the question is about the others.

Disagreements beyond the 5 are put aside with `teruji profile later`. They aren't in the pack, so nothing tests or fixes them. `check` names them, and lists them again after the next finished run, or when the promise's file changes. If the docs are out of date and no test can show what is right today, the person can leave the promise open, and nothing tests it.

With no usable docs, the one question is "What must your app never get wrong?". It counts as one of the 5.

An answer counts until the promise's file changes. When the docs change, `check` names the parts that changed since the profile was last ready, and only the promises from those parts need work.

When nothing is left to settle, `check` locks the pack itself. This replaces the last point of [record 4](0004-rules-from-docs.md) for profiles. Packs from `teruji profile write` still need `teruji approve`.

## Consequences

Promises on which docs and app agree are never shown to a person, so a wrong promise that the app happens to meet goes unnoticed. No person reads those promises before the lock, and `check` says how many there are and where to read them. The same agent writes the tests and runs the check that locks them.

The app runs without internet. An endpoint that answers with a server error, or not at all, only because it can't reach an outside service counts as a bug. `check` tells the agent to take such a test out, but code can't tell the difference.
