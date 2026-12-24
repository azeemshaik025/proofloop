---
name: teruji-profile
description: Writes a Teruji profile, which holds what a project's docs promise, with tests for each promise. Use when someone mentions Teruji and wants to profile a project, get a repository ready for it, or update its profile after the docs or the code changed.
---

# Write a Teruji profile

A profile holds what a project **promises**, and tests that show whether the app keeps each promise. Docs and people decide what is right. `teruji profile check` decides when the profile is done.

The commands below belong to `teruji profile`. If it is missing, run `uv tool install git+https://github.com/terujihq/teruji`. If `teruji` is still not found, run `uv tool update-shell`, and use `~/.local/bin/teruji` until the next shell. `check` also needs Docker, which must be running. The install, `check` and `teruji run` need the network, Docker, `~/.teruji`, `~/.cache/teruji` and `~/.local/share/teruji`. If a sandbox blocks them, ask the person to allow it.

## Steps

1. **Look, and ask what the project is.** Run `look <project>`. It reads the last commit. If it names a way on, such as `--without redis`, see in the code whether that fits the project, and if it does, run `look` again with it. Then it asks what kind of project this is. Only the person can answer that, even if the code leaves you no doubt: show them the question as it is printed, wait for their answer, and write nothing before it. Then run `look` once more, with `--kind api-backend` if they say that it has an API, whatever else it is, or else with the kind that they named. A profile that has a `kind` already holds their answer: use it, and do not ask again. Done when `look` prints the first lines of `app.yaml`. If it says that the project cannot be tested, give the person its reasons and stop.
2. **Choose the docs.** The profile lives in `~/.teruji/<project>`, outside the project, so that its hidden tests stay hidden. Write its `app.yaml`: the lines that `look` printed, with what the person corrected, then `docs:`, a list of the pages that say how the app must behave, or parts of them in quotes, such as `"docs/api.md: Orders"`. A part comes with the parts below it. A first profile holds about 20 promises and is ready in about an hour, so take only the parts where the most is at stake, in the order of step 6. That is often 2,000 to 3,000 words. The rest comes later, with "Update a profile". If no page says how the app must behave, write `docs: []` and ask one question: "What must your app never get wrong?" Keep each thing they name with `promise <profile> "<their words>"`, which prints the quote for step 3. If they name nothing, stop. Done when you have told the person, without waiting for a reply: "I'm writing a first profile from <the chosen parts>. Tell me if that is wrong." Add what you chose in step 1, such as "The tests run without Redis."
3. **Write the promises from the docs alone.** Read `guide promises` and the chosen docs. Leave the code closed until step 4: whoever has seen the code writes tests for what it does, not for what it should do. If you can start a subagent, hand it this step: the pages, `guide promises` and the folder to write in. It opens those pages and nothing else in the project. Then run `check <profile> --repo <project>`. Done when it lists nothing under CORRECT, and every sentence that it still lists promises nothing that a request can show. If that takes far more than 20 promises, take the least risky parts out of `docs`.
4. **Make the tests run.** Read `guide tests`, then the code: how the app starts, how users log in, what the seed creates. Give every test its `steps`, and keep its `expect`. Run `check` in the background, because it takes minutes. Done when nothing is left under CORRECT.
5. **Attack the promises.** Read the code again, now for input that could break a promise, and add a test for each. The docs decide the answer, the code suggests the question. On the way, compare each test with its quote once more and take out what the quote does not say, because a test that passes is never looked at again. Done when you have gone through every promise and run `check` again.
6. **Settle the disagreements** under ASK A PERSON. Read each quote again. If your test expects more than the quote says, correct the test: what the docs leave open is neither a promise nor a question. If the failing tests of a promise show different kinds of cases, such as an order that is already shipped and one that is only packed, give each kind its own promise file first, because the person may decide them differently.

   After step 1, a person answers at most 5 questions before a run, and the question of step 2 is one of them. If more promises are listed, use every question that is left, for those where the most is at stake, in this order: someone sees or changes what is not theirs, data is lost or wrong (even if only sometimes), money, what most users do every day. Put the others aside with `later <profile> <promise>...`. Then ask everything in one message, with one example for each promise, in words that a customer of the app would use, and in this form:

   > Your docs and your app disagree in 9 places. These 5 matter most, and the others can wait until after the run. Reply in one line, such as "1A 2B 3A 4A 5B", or tell me what is right.
   >
   > 1. A customer cancelled an order that had already been shipped, and the app accepted it. The docs say that a shipped order cannot be cancelled.
   >    A. The docs are right. Teruji reports a bug.
   >    B. The app is right. An order can be cancelled until it arrives, and Teruji tests that from now on.
   > 2. ...

   B says something that a request can show. If nothing can show it, B is "Leave it open. Teruji does not test this."

   Keep each reply with `answer <profile> <promise> app|docs --asked "<that question>" --said "<their reply>"`. For B, add `--today "<what is right today>"` and write the promise that it prints. If B leaves it open, leave out `--today`. Done when `check` says READY.
7. **Hand over.** Give the person the command that `check` prints, and what it says under READY in plain words: what Teruji sees, what the profile covers and what not yet, which promises the app breaks, with the example of each that nobody was asked about, how many come straight from the docs, that nobody has read those yet and where they are. If the API file is out of date, say so in one line, with one example. If some are for after the run, say that nothing has to be decided about them now. Name the pages that were too thin in one line. A new session should fix the bugs, because this one knows the hidden tests. What the person wants to add, although no page says it, you keep with `promise <profile> "<their words>"`.

A reply that settles nothing is not an answer: ask once more, with a simpler example. A wish for another design is neither an answer nor a promise. If nobody is there to answer, stop at step 1 or 6 and list what is open.

## After a run

Run `check`. It lists the disagreements that are next, and the tests that the run suggested. Settle both in one message, as in step 6. The suggested tests come last, as one numbered list: what each tries, and whether the app passes it today. The person replies with "all", "none" or numbers. Add those with `accept <profile> <test>...`, which declines the others, and run `check` again.

If the run fixed something, `teruji --state <profile>/runs pull-request <run>` prints everything that would become public. Show the person all of it, and add `--yes` only after they said yes to that.

## Update a profile

Start with `check`. It names the parts of the docs that changed. Take only those through steps 3 to 7. To cover more of the docs, add parts to `docs` in `app.yaml`, about 20 promises at a time, and take them through the same steps.

## Two limits

- The project stays exactly as it is. A test that fails is a result.
- A person decides every disagreement. Keep what they saw and what they wrote, word for word.
