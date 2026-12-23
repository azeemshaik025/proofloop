# How a fix is proven

An AI writes each fix, but code decides whether it is kept. Each promise has tests that send requests to your app and check the answers, and at least 2 hidden tests that the AI writing the fix never sees. A fix has to pass five checks, in this order:

1. It changes only the folders you allowed.
2. The broken test fails on the old code. If it passes there, the fix proves nothing and is set aside.
3. The broken test passes on the new code, again and again. A bug that shows up every time needs 5 passes in a row. A bug that shows up only sometimes needs more:

   | The old code failed | Passes in a row |
   |---|---|
   | 1 run in 2 | 5 |
   | 1 run in 5 | 14 |
   | 1 run in 10 | 29 |
   | 1 run in 20 | 59 |

   A bug that is still there would slip through only about 5% of the time.
4. Every other test passes. A test that also fails on the old code is an older bug and does not count against the fix.
5. The hidden tests of the same promise pass.

After a failure in check 1, 3 or 4, the AI is told why and may try twice more. After a failure in check 5, it is told nothing.

A fix that passes goes to a second AI, which can only stop it, never let through a fix that failed. A kept fix is one commit on a branch called `stabilized`. Your `main` is never changed, and nothing is pushed.

Then every test runs again on the fixed code, and each hidden test once more. A hidden test that fails now is a new bug, and the AI that fixes it never sees that test.

What we have not seen yet: in our exam, all 89 fixes passed these checks the first time. So the checks have never had to turn a real fix down, only fixes we made up to try them.

The decisions behind this are in records [6](adr/0006-always-or-sometimes.md), [8](adr/0008-proof.md), [9](adr/0009-reviewer-blocks.md), [10](adr/0010-stabilized-branch.md) and [14](adr/0014-last-search.md).
