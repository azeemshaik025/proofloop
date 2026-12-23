# Exam score

Run `e1` on 2026-12-22, on commit bc803a7. The rules and pass marks are in [decision record 12](../docs/adr/0012-exam.md).

There were 70 copies of the sample app: 40 with one planted bug each, and 30 with a harmless change to catch false alarms. Each copy ran 3 times. In a run, every test had to pass once, one AI fixed each bug with up to 2 retries, and the run stopped at $1.50 or 45 minutes. A bug counts as found or fixed when that happened in at least 2 of its 3 runs.

Weaknesses:

- Claude wrote the bugs and the fixes. Record 12 asks for bugs from another vendor's model, and no such key was available.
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

