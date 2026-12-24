# How a fix is proven

[The model](../README.md#what-it-costs-and-where-your-code-goes) writes each fix, but code decides whether it is kept. Each promise has tests that send requests to your app and check the answers. It also has at least 2 hidden tests, which the model never sees while it writes the fix. A fix has to pass five checks, in this order:

1. It changes only the folders you allowed.
2. The failed test fails again on the old code. If it passes there, the fix proves nothing and is set aside.
3. The failed test passes on the new code, again and again. A bug that shows up every time needs 5 passes in a row. A bug that shows up only sometimes needs more:

   | The old code failed | Passes in a row |
   |---|---|
   | 1 run in 2 | 5 |
   | 1 run in 5 | 14 |
   | 1 run in 10 | 29 |
   | 1 run in 20 | 59 |

   A bug that is still there would slip through only about 5% of the time.
4. Every other test passes. A test that also fails on the old code is an older bug and does not count against the fix.
5. The hidden tests of the same promise pass.

After a failure in check 1, 3 or 4, the model is told why and may try twice more. After a failure in check 5, it is told nothing.

Next, Teruji checks the tests that prove the fix: the failed test and the hidden ones. It runs them again and changes your app's answers before the tests see them. It changes the status code. If the answer is a success with a body, each test also runs once with a false body and false headers. Now they must fail. If one still passes, that test is at fault and not the fix. Then Teruji keeps no fix for that bug, and the report names the test.

Last, a second session with the model reviews the fix. It can reject the fix, but it cannot approve one that failed a check. A kept fix is one commit on a branch called `stabilized`. Your `main` is never changed, and nothing is pushed unless you ask for it.

Teruji does not run your project's own tests, so run them on `stabilized` before you merge. But the model reads them. If one of them expects the wrong answer that Teruji found, the model writes no fix. If one of them expects what a fix removes, the second session rejects that fix. The report names the test in both cases.

Then every test runs again on the fixed code, and each hidden test once more. If another test had failed too, it has to pass 5 times on the fixed code, or 59 times if it failed only sometimes. A hidden test that fails now is a new bug, and the session that fixes it never sees that test.

What we have not seen yet: in our exam, all 89 fixes passed the five checks the first time. The check of the tests is newer than the exam. So the checks have never had to turn a real fix down, only fixes we made up to try them.

The decisions behind this are in records [6](adr/0006-always-or-sometimes.md), [8](adr/0008-proof.md), [9](adr/0009-reviewer-blocks.md), [10](adr/0010-stabilized-branch.md), [14](adr/0014-last-search.md) and [24](adr/0024-notice-a-false-answer.md).
