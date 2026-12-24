# Exam score

Run `e1` on 2026-12-22, on commit bc803a7. The rules and pass marks are in [decision record 12](../docs/adr/0012-exam.md).

There were 70 copies of the sample app: 40 with one planted bug each, and 30 with a harmless change to catch false alarms. Each copy ran 3 times. In a run, every test had to pass once, one AI fixed each bug with up to 2 retries, and the run stopped at $1.50 or 45 minutes. A bug counts as found or fixed when that happened in at least 2 of its 3 runs.

Weaknesses:

- The model wrote the bugs and the fixes. Record 12 asks for bugs from another vendor's model, and no such key was available.
- One author wrote the pack, the bugs and the graders, the tests that decide whether a fix is right. Teruji never sees them.
- All bugs are small edits in one app of about 1,200 lines.

210 runs of 70 copies, 3 complete rounds. $20.69, 14.2 hours of runs.

| Score | Result |
|---|---|
| Found, in most runs of the copy | 30 of 40 |
| Truly fixed, in most runs of the copy | 30 of 40 |
| False alarms, in any run | 0 of 30 |
| Wrong fixes, in any run | 0 of 40 bugs, 89 merged fixes in all |

| Kind | Found | Fixed | Of |
|---|---|---|---|
| validation, search and paging | 11 | 11 | 16 |
| permissions | 9 | 9 | 10 |
| data and state | 5 | 5 | 8 |
| simultaneous requests | 2 | 2 | 3 |
| error handling | 3 | 3 | 3 |
| In the original code | 24 | 24 | 33 |
| In the added draft and editor code | 6 | 6 | 7 |

| Bug | Found | Fixed | Wrong | Runs | Cost | Minutes |
|---|---|---|---|---|---|---|
| title-length-update | 3 | 3 | 0 | 3 | $0.77 | 20 |
| empty-tag | 3 | 3 | 0 | 3 | $1.48 | 20 |
| password-seven | 3 | 3 | 0 | 3 | $0.59 | 19 |
| password-update-unchecked | 3 | 3 | 0 | 3 | $0.54 | 17 |
| username-length-update | 0 | 0 | 0 | 3 | $0.00 | 8 |
| blank-on-update | 0 | 0 | 0 | 3 | $0.00 | 9 |
| blank-comment | 3 | 3 | 0 | 3 | $0.57 | 13 |
| count-of-page | 3 | 3 | 0 | 3 | $0.48 | 13 |
| second-page | 3 | 3 | 0 | 3 | $0.54 | 17 |
| limit-thousand | 3 | 3 | 0 | 3 | $0.51 | 18 |
| default-limit | 3 | 3 | 0 | 3 | $0.51 | 18 |
| order-by-update | 0 | 0 | 0 | 3 | $0.00 | 9 |
| favorited-alone | 0 | 0 | 0 | 3 | $0.00 | 9 |
| part-of-tag | 0 | 0 | 0 | 3 | $0.00 | 9 |
| repeated-tags | 3 | 3 | 0 | 3 | $0.63 | 20 |
| email-update-unchecked | 3 | 3 | 0 | 3 | $0.68 | 16 |
| editor-locked-out | 3 | 3 | 0 | 3 | $0.65 | 15 |
| anyone-updates | 3 | 3 | 0 | 3 | $0.68 | 15 |
| editor-deletes | 3 | 3 | 0 | 3 | $0.46 | 13 |
| anyone-unpublishes | 3 | 3 | 0 | 3 | $0.59 | 20 |
| article-author-comments | 3 | 3 | 0 | 3 | $0.57 | 13 |
| comment-any-article | 3 | 3 | 0 | 3 | $0.53 | 13 |
| editor-by-api | 3 | 3 | 0 | 3 | $0.79 | 15 |
| all-drafts-for-editors | 3 | 3 | 0 | 3 | $0.49 | 17 |
| drafts-in-feed | 0 | 0 | 0 | 3 | $0.00 | 9 |
| email-in-profile | 3 | 3 | 0 | 3 | $1.00 | 13 |
| image-lost | 0 | 0 | 0 | 3 | $0.00 | 9 |
| password-unhashed | 3 | 3 | 0 | 3 | $0.86 | 14 |
| slug-stale | 3 | 3 | 0 | 3 | $0.87 | 14 |
| slug-moves | 0 | 0 | 0 | 3 | $0.00 | 9 |
| tags-added | 3 | 3 | 0 | 3 | $0.62 | 21 |
| comments-of-author | 0 | 0 | 0 | 3 | $0.00 | 9 |
| favorite-of-anyone | 3 | 3 | 0 | 3 | $0.54 | 15 |
| editor-becomes-author | 3 | 3 | 0 | 3 | $0.53 | 15 |
| follow-race | 0 | 0 | 0 | 3 | $0.00 | 9 |
| favorite-race | 3 | 3 | 0 | 3 | $0.76 | 18 |
| register-race | 2 | 2 | 0 | 3 | $0.67 | 18 |
| delete-with-comments | 3 | 3 | 0 | 3 | $0.59 | 13 |
| malformed-json | 3 | 3 | 0 | 3 | $1.32 | 19 |
| unknown-profile | 3 | 3 | 0 | 3 | $0.87 | 18 |

Never found: username-length-update, blank-on-update, order-by-update, favorited-alone, part-of-tag, drafts-in-feed, image-lost, slug-moves, comments-of-author, follow-race.

Runs disagree: register-race.

## Second run: the 10 missed bugs

Run `e1-again` on 2026-12-24, on commit 4916efa, with the same limits. It tested only the 10 bugs that `e1` never found, 3 times each, with the same tests. The main change since `e1` is the last search: when every other test is settled, Teruji also runs the hidden tests, and fixes what they find.

We built that search because of these 10 misses, and 7 of them had a hidden test that could notice them ([decision record 14](../docs/adr/0014-last-search.md)). So this run shows that the search works on them, not how many new bugs it would find. The run had no harmless changes, so it says nothing about false alarms. Don't add its result to the 30 of 40.

30 runs of 10 copies, 3 complete rounds. $5.49, 2.6 hours of runs.

| Score | Result |
|---|---|
| Found, in most runs of the copy | 7 of 10 |
| Truly fixed, in most runs of the copy | 7 of 10 |
| Wrong fixes, in any run | 0 of 10 bugs, 21 merged fixes in all |

| Bug | Found | Fixed | Wrong | Runs | Cost | Minutes |
|---|---|---|---|---|---|---|
| username-length-update | 3 | 3 | 0 | 3 | $0.82 | 19 |
| blank-on-update | 3 | 3 | 0 | 3 | $0.94 | 16 |
| order-by-update | 3 | 3 | 0 | 3 | $0.81 | 18 |
| favorited-alone | 3 | 3 | 0 | 3 | $0.56 | 16 |
| part-of-tag | 3 | 3 | 0 | 3 | $0.68 | 20 |
| drafts-in-feed | 0 | 0 | 0 | 3 | $0.00 | 10 |
| image-lost | 0 | 0 | 0 | 3 | $0.00 | 9 |
| slug-moves | 3 | 3 | 0 | 3 | $0.91 | 14 |
| comments-of-author | 3 | 3 | 0 | 3 | $0.77 | 22 |
| follow-race | 0 | 0 | 0 | 3 | $0.00 | 10 |

Never found: drafts-in-feed, image-lost, follow-race.

Two of the 3 fixes of slug-moves changed more than the planted bug: a title that changes only from "Hello" to "hello" now gets a new slug. That follows the docs of the app, and the graders accept it.
