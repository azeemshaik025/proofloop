# Blog API

Send and receive JSON. Requests that need a user carry the header `Authorization: Token <token>`. The exact request and response shapes are in `openapi.yml`.

## Errors

A blank value is one that is missing, `null` or empty. Every error has the form `{"errors": {"<field>": ["<message>"]}}`.

| Status | When |
|---|---|
| 400 | The request body is not valid JSON. |
| 401 | The endpoint needs a user and the token is missing or invalid. |
| 403 | The user may see the thing but may not do this to it. |
| 404 | The thing does not exist, or the user may not see it. |
| 409 | The request conflicts with the current state. |
| 422 | A value fails validation. The error names the field. |

No request may cause a 500 response. A request that is rejected changes nothing.

## Accounts

- Registering needs an email, a username and a password, and returns 201 with the user and a token.
- Two accounts never share an email or a username. A registration or profile update that would cause this returns 409 and names the field that is taken.
- A malformed email address returns 422.
- A password has at least 8 characters, both when registering and when changing it.
- A username has 1 to 60 characters.
- Logging in with a wrong password or an unknown email returns 401.
- `PUT /api/user` changes only the fields that are sent. After a password change, the new password works and the old one does not.
- A response never includes a password or a password hash. Only the user's own account responses include their email address.

## Profiles

- Anyone can read a profile.
- `following` says whether the user making the request follows that profile. It is `false` without a token.
- Following a profile twice returns 409. Unfollowing a profile that is not followed returns 409.
- A user cannot follow themselves. Trying to returns 403.

## Articles

- Creating an article needs a title, a description and a body. Each one must not be blank.
- A title has at most 150 characters. A tag has 1 to 100 characters.
- Two articles never share a slug, even when they have the same title or are created at the same moment.
- `PUT /api/articles/{slug}` changes only the fields that are sent. The slug changes when the title changes and stays the same otherwise.
- Sending `tagList` in an update replaces all the tags. Leaving it out keeps them.
- `tagList` is in alphabetical order and has no duplicates.
- Only the author or an editor can update an article. The author does not change when an editor updates it.
- Only the author can delete an article. Deleting it also deletes its comments.

## Drafts and publishing

- An article is `published` unless it is created with the status `draft`.
- Only its author and editors can see a draft. For anyone else, every request about it returns 404.
- Drafts never appear in the article list, the feed or the tag list, for any user.
- `GET /api/articles/drafts` lists the user's own drafts and nobody else's.
- `POST /api/articles/{slug}/publish` publishes a draft and `DELETE` on the same path turns it back into a draft. The author and editors can do both.
- Publishing a published article returns 409. Unpublishing a draft returns 409.
- When several requests publish the same draft at the same moment, exactly one succeeds.
- A draft cannot be favorited or commented on. Trying to returns 409.

## Lists

- `GET /api/articles` and `GET /api/articles/feed` return the most recently created articles first, without their bodies.
- `limit` is between 1 and 100 and is 20 by default. `offset` is 0 or more and is 0 by default. Any other value returns 422.
- `articlesCount` is the number of articles that match, not the number on the page.
- Reading page after page returns every article once.
- `tag`, `author` and `favorited` filter the list. When several are given, an article must match all of them.
- The feed has only articles by the authors the user follows.
- `GET /api/tags` lists each tag used by a published article once, in alphabetical order.

## Favorites

- `favoritesCount` is the number of users who favorited the article, in every response that includes the article.
- `favorited` says whether the user making the request favorited it. It is `false` without a token.
- Favoriting an article twice returns 409, also when both requests arrive at the same moment. Unfavoriting an article that is not favorited returns 409, also when requests arrive at the same moment.

## Comments

- Anyone who can see an article can read its comments, most recent first.
- A comment's body must not be blank.
- The comment's author, the article's author and editors can delete a comment. Anyone else gets 403.
- A comment can only be deleted through the article it belongs to. Through any other article it returns 404.

## Editors

An editor is a user with the editor role. The role cannot be gained through the API.
