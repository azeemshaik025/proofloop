# Changes to the blog app

Based on https://github.com/c4ffein/realworld-django-ninja at commit `33b88f12b9d1b67bf26c330d5d293478fc97d797` (MIT, see `blog.LICENSE`). This file and the licence sit outside `targets/blog/` so that an agent fixing the app does not see where it came from.

## Removed

Tests, frontends, the admin site, the tag library migration, SQLite support, and the upstream names. The migrations are regenerated from the models.

## Added

Draft and published status, publish and unpublish, the drafts list, the editor role, a `seed` command, `docs/api.md` and `docs/openapi.yml`.

## Bugs fixed

- An invalid token returned 500.
- A username or email taken by another user returned 500 on profile update.
- A username over 60 characters or an image over 200 characters returned 500 on profile update.
- A title over 150 characters or a tag over 100 characters returned 500.
- A `null` title, description or body returned 500 on article update.
- A negative `limit` or `offset` returned 500.
- A NUL character in any text returned 500.
- The article list always showed `favorited: false`, because it ignored the token.
- `favoritesCount` was wrong when the list was filtered by `favorited`.
- An article titled "Feed" could not be opened.
- Titles with no letters or digits produced an empty slug.
- Updating an article's title to the same value could change its slug.
- Two simultaneous articles with one title returned 409 for the second.
- Simultaneous favorites or follows by one user all returned 200.
- A comment could be deleted through a different article.
- The registration password had no minimum length.
