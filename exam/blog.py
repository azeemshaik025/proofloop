"""The exam: 40 bugs and 30 harmless changes. Written from the app's code and docs, without looking at the pack."""

from teruji.exam import Copy

ARTICLES, ARTICLE_SCHEMAS, ARTICLE_MODELS = (f"apps/articles/{n}.py" for n in ("api", "schemas", "models"))
ACCOUNTS, ACCOUNT_SCHEMAS = "apps/accounts/api.py", "apps/accounts/schemas.py"
COMMENTS, COMMENT_SCHEMAS, COMMENT_MODELS = (f"apps/comments/{n}.py" for n in ("api", "schemas", "models"))
URLS, TOKENS = "config/urls.py", "helpers/jwt_utils.py"


def titles(reply):
    return [a["title"] for a in reply.body["articles"]]


def new(**article):
    return {"article": {"title": "New", "description": "About", "body": "Text", **article}}


# Validation, search and paging


def title_length_on_update(api):
    slug = api.article()["slug"]
    assert api("alice", "PUT", f"/articles/{slug}", {"article": {"title": "x" * 151}}).status == 422
    assert api("alice", "PUT", f"/articles/{slug}", {"article": {"title": "x" * 150}}).status == 200


def empty_tag(api):
    assert api("alice", "POST", "/articles", new(tagList=[""])).status == 422
    slug = api.article(tagList=["a"])["slug"]
    assert api("alice", "PUT", f"/articles/{slug}", {"article": {"tagList": ["b", ""]}}).status == 422


def short_password(api):
    user = {"email": "dan@example.com", "username": "dan", "password": "1234567"}
    assert api(None, "POST", "/users", {"user": user}).status == 422
    assert api("bob", "PUT", "/user", {"user": {"password": "1234567"}}).status == 422
    assert api(None, "POST", "/users", {"user": {**user, "password": "12345678"}}).status == 201


def short_password_on_update(api):
    for password in ("1", "1234567"):
        assert api("bob", "PUT", "/user", {"user": {"password": password}}).status == 422
    assert api.login("bob@example.com").status == 200


def username_length_on_update(api):
    assert api("bob", "PUT", "/user", {"user": {"username": "b" * 61}}).status == 422
    assert api("bob", "PUT", "/user", {"user": {"username": "b" * 60}}).status == 200


def blank_on_update(api):
    slug = api.article()["slug"]
    for field in ("title", "description", "body"):
        for value in ("", None):
            reply = api("alice", "PUT", f"/articles/{slug}", {"article": {field: value}})
            assert reply.status == 422 and field in reply.body["errors"], (field, value, reply)


def blank_comment(api):
    slug = api.article()["slug"]
    assert api("bob", "POST", f"/articles/{slug}/comments", {"comment": {"body": ""}}).status == 422
    assert api("bob", "POST", f"/articles/{slug}/comments", {"comment": {"body": "x"}}).status == 201


def count_of_all(api):
    for n in range(3):
        api.article(title=f"T{n}", status="draft" if n == 2 else "published")
    assert api(None, "GET", "/articles?limit=1").body["articlesCount"] == 2
    assert api(None, "GET", "/articles?offset=5").body["articlesCount"] == 2
    api("bob", "POST", "/profiles/alice/follow")
    assert api("bob", "GET", "/articles/feed?limit=1").body["articlesCount"] == 2


def pages(api):
    for n in range(5):
        api.article(title=f"T{n}")
    for size in (1, 2, 3):
        seen = [t for at in range(0, 6, size) for t in titles(api(None, "GET", f"/articles?limit={size}&offset={at}"))]
        assert seen == ["T4", "T3", "T2", "T1", "T0"], seen


def limit_above_100(api):
    for path in ("/articles", "/articles/feed", "/articles/drafts"):
        assert api("alice", "GET", f"{path}?limit=101").status == 422
        assert api("alice", "GET", f"{path}?limit=100").status == 200


def default_limit(api):
    for n in range(21):
        api.article(title=f"T{n}")
    assert len(titles(api(None, "GET", "/articles"))) == 20


def newest_first(api):
    slug = api.article(title="Old")["slug"]
    api.article(title="Young")
    api("alice", "PUT", f"/articles/{slug}", {"article": {"body": "Changed"}})
    assert titles(api(None, "GET", "/articles")) == ["Young", "Old"]


def all_filters(api):
    one = api.article(title="One", tagList=["x"])["slug"]
    two = api.article("bob", title="Two", tagList=["x"])["slug"]
    api.article(title="Three")
    for slug in (one, two):
        api("carol", "POST", f"/articles/{slug}/favorite")
    assert titles(api(None, "GET", "/articles?favorited=carol&author=bob")) == ["Two"]
    assert titles(api(None, "GET", "/articles?favorited=carol&tag=x&author=alice")) == ["One"]
    assert titles(api(None, "GET", "/articles?author=alice&tag=x")) == ["One"]
    assert titles(api(None, "GET", "/articles?favorited=carol&tag=y")) == []


def whole_tag(api):
    api.article(title="One", tagList=["python", "pypi"])
    api.article(title="Two", tagList=["py"])
    assert titles(api(None, "GET", "/articles?tag=py")) == ["Two"]


def tags_once(api):
    api.article(title="One", tagList=["a", "b"])
    api.article(title="Two", tagList=["b", "a"])
    assert api(None, "GET", "/tags").body["tags"] == ["a", "b"]


def email_format_on_update(api):
    for email in ("nope", "a@", "@b.com"):
        assert api("bob", "PUT", "/user", {"user": {"email": email}}).status == 422
    assert api("bob", "GET", "/user").body["user"]["email"] == "bob@example.com"


# Permissions


def editor_can_edit(api):
    draft = api.article(status="draft")["slug"]
    assert api("erin", "PUT", f"/articles/{draft}", {"article": {"body": "New"}}).status == 200
    assert api("erin", "POST", f"/articles/{draft}/publish").status == 200
    assert api("erin", "DELETE", f"/articles/{draft}/publish").status == 200


def stranger_cannot_update(api):
    slug = api.article()["slug"]
    assert api("bob", "PUT", f"/articles/{slug}", {"article": {"body": "Mine"}}).status == 403
    assert api(None, "GET", f"/articles/{slug}").body["article"]["body"] == "Text"


def only_author_deletes(api):
    slug = api.article()["slug"]
    for user in ("erin", "bob"):
        assert api(user, "DELETE", f"/articles/{slug}").status == 403
    assert api("alice", "DELETE", f"/articles/{slug}").status == 204


def stranger_cannot_unpublish(api):
    slug = api.article()["slug"]
    assert api("bob", "DELETE", f"/articles/{slug}/publish").status == 403
    assert api(None, "GET", f"/articles/{slug}").status == 200


def who_deletes_comments(api):
    slug = api.article()["slug"]
    for user, status in (("carol", 403), ("bob", 204), ("alice", 204), ("erin", 204)):
        path = f"/articles/{slug}/comments"
        number = api("bob", "POST", path, {"comment": {"body": "Hi"}}).body["comment"]["id"]
        assert api(user, "DELETE", f"{path}/{number}").status == status, user


def comment_of_other_article(api):
    one, two = api.article(title="One")["slug"], api.article(title="Two")["slug"]
    number = api("bob", "POST", f"/articles/{one}/comments", {"comment": {"body": "Hi"}}).body["comment"]["id"]
    assert api("bob", "DELETE", f"/articles/{two}/comments/{number}").status == 404
    assert len(api(None, "GET", f"/articles/{one}/comments").body["comments"]) == 1


def no_editor_by_api(api):
    slug = api.article(status="draft")["slug"]
    api("bob", "PUT", "/user", {"user": {"is_editor": True, "isEditor": True, "bio": "x"}})
    assert api("bob", "GET", f"/articles/{slug}").status == 404


def own_drafts_only(api):
    api.article(title="Hers", status="draft")
    api.article("erin", title="Mine", status="draft")
    reply = api("erin", "GET", "/articles/drafts")
    assert titles(reply) == ["Mine"] and reply.body["articlesCount"] == 1


def no_drafts_in_feed(api):
    api.article(title="Draft", status="draft")
    api.article(title="Out")
    api("erin", "POST", "/profiles/alice/follow")
    assert titles(api("erin", "GET", "/articles/feed")) == ["Out"]


def no_foreign_email(api):
    slug = api.article()["slug"]
    comment = api("alice", "POST", f"/articles/{slug}/comments", {"comment": {"body": "Hi"}}).body
    for body in (
        api("bob", "GET", "/profiles/alice").body,
        api("bob", "GET", f"/articles/{slug}").body,
        api("bob", "GET", "/articles").body,
        comment,
    ):
        assert "alice@example.com" not in str(body)


# Data and state


def image_kept(api):
    api("bob", "PUT", "/user", {"user": {"image": "https://example.com/b.png", "bio": "Me"}})
    user = api("bob", "PUT", "/user", {"user": {"username": "bobby"}}).body["user"]
    assert (user["image"], user["bio"]) == ("https://example.com/b.png", "Me")


def password_change(api):
    assert api("bob", "PUT", "/user", {"user": {"password": "another-one"}}).status == 200
    assert api.login("bob@example.com", "another-one").status == 200
    assert api.login("bob@example.com").status == 401


def slug_follows_title(api):
    slug = api.article(title="First")["slug"]
    changed = api("alice", "PUT", f"/articles/{slug}", {"article": {"title": "Second"}}).body["article"]["slug"]
    assert changed != slug and api(None, "GET", f"/articles/{changed}").status == 200
    assert api(None, "GET", f"/articles/{slug}").status == 404


def slug_stays(api):
    api.article(title="Same")
    slug = api.article("bob", title="Same")["slug"]
    for change in ({"body": "New"}, {"title": "Same", "body": "Newer"}):
        assert api("bob", "PUT", f"/articles/{slug}", {"article": change}).body["article"]["slug"] == slug


def tags_replaced(api):
    slug = api.article(tagList=["a", "b"])["slug"]
    article = api("alice", "PUT", f"/articles/{slug}", {"article": {"tagList": ["c"]}}).body["article"]
    assert article["tagList"] == ["c"]


def comments_counted_by_article(api):
    one, two = api.article(title="One")["slug"], api.article(title="Two")["slug"]
    api("bob", "POST", f"/articles/{one}/comments", {"comment": {"body": "First"}})
    api("bob", "POST", f"/articles/{one}/comments", {"comment": {"body": "Second"}})
    comments = api(None, "GET", f"/articles/{one}/comments").body["comments"]
    assert [c["body"] for c in comments] == ["Second", "First"]
    assert api(None, "GET", f"/articles/{two}/comments").body["comments"] == []


def own_favorite_only(api):
    slug = api.article()["slug"]
    api("bob", "POST", f"/articles/{slug}/favorite")
    for user, expected in (("bob", True), ("carol", False), (None, False)):
        article = api(user, "GET", f"/articles/{slug}").body["article"]
        assert (article["favorited"], article["favoritesCount"]) == (expected, 1), user


def author_stays(api):
    slug = api.article()["slug"]
    article = api("erin", "PUT", f"/articles/{slug}", {"article": {"title": "Edited"}}).body["article"]
    assert article["author"]["username"] == "alice"
    assert api("alice", "DELETE", f"/articles/{article['slug']}").status == 204


# Simultaneous requests


def follow_at_once(api):
    assert api.race(12, "bob", "POST", "/profiles/alice/follow") == [200] + [409] * 11


def favorite_at_once(api):
    slug = api.article()["slug"]
    assert api.race(12, "bob", "POST", f"/articles/{slug}/favorite") == [200] + [409] * 11


def register_at_once(api):
    user = {"email": "dan@example.com", "username": "dan", "password": "password123"}
    assert api.race(12, None, "POST", "/users", {"user": user}) == [201] + [409] * 11


# Error handling


def delete_with_comments(api):
    slug = api.article()["slug"]
    api("bob", "POST", f"/articles/{slug}/comments", {"comment": {"body": "Hi"}})
    assert api("alice", "DELETE", f"/articles/{slug}").status == 204
    assert api(None, "GET", f"/articles/{slug}").status == 404


def malformed_json(api):
    for method, path in (("POST", "/articles"), ("PUT", "/user")):
        reply = api("alice", method, path, raw='{"article": ')
        assert reply.status == 400 and reply.body["errors"], reply


def unknown_profile(api):
    for user in ("bob", None):
        reply = api(user, "GET", "/profiles/nobody")
        assert reply.status == 404 and reply.body["errors"], reply


VALIDATION, PERMISSION, DATA = "validation, search and paging", "permissions", "data and state"
RACE, ERRORS, HARMLESS = "simultaneous requests", "error handling", "harmless"
CAN_EDIT = "    if not can_edit(request.user, article):\n        raise AuthorizationError\n"
BLANK = "        if not v:\n"
PASSWORD_CHECK = "        return valid_password(v) if isinstance(v, str) else v\n"

BUGS = [
    Copy("title-length-update", VALIDATION,
         [(ARTICLE_SCHEMAS, "title: Title | None = None", "title: str | None = None")], title_length_on_update),
    Copy("empty-tag", VALIDATION,
         [(ARTICLE_SCHEMAS, "Field(min_length=1, max_length=100)", "Field(max_length=100)")], empty_tag),
    Copy("password-seven", VALIDATION, [(ACCOUNT_SCHEMAS, "if 0 < len(v) < 8:", "if 0 < len(v) < 7:")], short_password),
    Copy("password-update-unchecked", VALIDATION,
         [(ACCOUNT_SCHEMAS, PASSWORD_CHECK, "        return v\n")], short_password_on_update),
    Copy("username-length-update", VALIDATION,
         [(ACCOUNT_SCHEMAS, "username: Annotated[Annotated[str, Field(max_length=60)] | None | _Empty",
           "username: Annotated[str | None | _Empty")], username_length_on_update),
    Copy("blank-on-update", VALIDATION,
         [(ARTICLE_SCHEMAS,
           "    def check_not_empty(cls, v: str | None) -> str | None:\n        if not v:\n",
           "    def check_not_empty(cls, v: str | None) -> str | None:\n        if v is None:\n")], blank_on_update),
    Copy("blank-comment", VALIDATION, [(COMMENT_SCHEMAS, BLANK, "        if v is None:\n")], blank_comment),
    Copy("count-of-page", VALIDATION,
         [(ARTICLES, "queryset.count(),", "len(articles),")], count_of_all),
    Copy("second-page", VALIDATION, [(ARTICLES, "[offset : offset + limit]", "[offset:limit]")], pages),
    Copy("limit-thousand", VALIDATION, [(ARTICLES, "ge=1, le=100)", "ge=1, le=1000)")], limit_above_100),
    Copy("default-limit", VALIDATION, [(ARTICLES, "Query(20, ge=1", "Query(10, ge=1")], default_limit),
    Copy("order-by-update", VALIDATION,
         [(ARTICLE_MODELS, 'order_by("-created", "-id")', 'order_by("-updated", "-id")')], newest_first),
    Copy("favorited-alone", VALIDATION,
         [(ARTICLES, "queryset.filter(favorites__username=favorited) if favorited",
           "Article.objects.published().filter(favorites__username=favorited) if favorited")], all_filters),
    Copy("part-of-tag", VALIDATION, [(ARTICLES, "tags__name=tag", "tags__name__startswith=tag")], whole_tag),
    Copy("repeated-tags", VALIDATION, [(ARTICLES, ".distinct().order_by", ".order_by")], tags_once),
    Copy("email-update-unchecked", VALIDATION,
         [(ACCOUNT_SCHEMAS, "        return valid_email(v) if isinstance(v, str) else v\n", "        return v\n")],
         email_format_on_update),
    Copy("editor-locked-out", PERMISSION,
         [(ARTICLES, "return user == article.author or user.is_editor", "return user == article.author")],
         editor_can_edit, added=True),
    Copy("anyone-updates", PERMISSION,
         [(ARTICLES, CAN_EDIT + "    changes = ", "    changes = ")], stranger_cannot_update),
    Copy("editor-deletes", PERMISSION,
         [(ARTICLES, "    if request.user != article.author:\n", "    if not can_edit(request.user, article):\n")],
         only_author_deletes, added=True),
    Copy("anyone-unpublishes", PERMISSION,
         [(ARTICLES, CAN_EDIT + "    published = ", "    published = ")], stranger_cannot_unpublish, added=True),
    Copy("article-author-comments", PERMISSION,
         [(COMMENTS, "request.user not in (comment.author, article.author)", "request.user != comment.author")],
         who_deletes_comments),
    Copy("comment-any-article", PERMISSION,
         [(COMMENTS, '"comment", id=comment_id, article=article)', '"comment", id=comment_id)')],
         comment_of_other_article),
    Copy("editor-by-api", PERMISSION,
         [(ACCOUNTS, '("email", "bio", "image", "username"):', '("email", "bio", "image", "username", "is_editor"):'),
          (ACCOUNT_SCHEMAS, "    password: Annotated[Annotated[str, Field(max_length=128)] | None | _Empty",
           "    is_editor: bool | _Empty = EMPTY\n"
           "    password: Annotated[Annotated[str, Field(max_length=128)] | None | _Empty")],
         no_editor_by_api, added=True),
    Copy("all-drafts-for-editors", PERMISSION,
         [(ARTICLES, "Article.objects.filter(status=Article.Status.DRAFT, author=request.user)",
           "Article.objects.visible_to(request.user).filter(status=Article.Status.DRAFT)")], own_drafts_only, added=True),
    Copy("drafts-in-feed", PERMISSION,
         [(ARTICLES, "Article.objects.published().filter(author__in", "Article.objects.visible_to(request.user).filter(author__in")],
         no_drafts_in_feed, added=True),
    Copy("email-in-profile", PERMISSION,
         [(ACCOUNT_SCHEMAS, '        fields = ["username"]\n', '        fields = ["username", "email"]\n')],
         no_foreign_email),
    Copy("image-lost", DATA,
         [(ACCOUNTS, '    if data.user.password != EMPTY:\n',
           '    if data.user.image == EMPTY:\n        request.user.image = None\n    if data.user.password != EMPTY:\n')],
         image_kept),
    Copy("password-unhashed", DATA,
         [(ACCOUNTS, "request.user.set_password(data.user.password)", "request.user.password = data.user.password")],
         password_change),
    Copy("slug-stale", DATA,
         [(ARTICLE_MODELS, "        self.title = title\n", "        self.title = title\n        if self.slug:\n            return\n")],
         slug_follows_title),
    Copy("slug-moves", DATA,
         [(ARTICLE_MODELS, "        if title == self.title:\n            return\n", "")], slug_stays),
    Copy("tags-added", DATA,
         [(ARTICLES, "article.tags.set([Tag.objects.get_or_create(name=name)[0] for name in tags])",
           "article.tags.add(*[Tag.objects.get_or_create(name=name)[0] for name in tags])")], tags_replaced),
    Copy("comments-of-author", DATA,
         [(COMMENTS, "Comment.objects.filter(article=article)", "Comment.objects.filter(article__author=article.author)")],
         comments_counted_by_article),
    Copy("favorite-of-anyone", DATA,
         [(ARTICLE_MODELS, "models.Exists(favorites.filter(user_id=user.id))", "models.Exists(favorites)")],
         own_favorite_only),
    Copy("editor-becomes-author", DATA,
         [(ARTICLES, "    save_article(article, title, tags)\n",
           "    article.author = request.user\n    save_article(article, title, tags)\n")], author_stays, added=True),
    Copy("follow-race", RACE,
         [(ACCOUNTS,
           "    _, created = User.followers.through.objects.get_or_create(from_user=profile, to_user=request.user)\n"
           "    if not created:\n"
           '        return conflict("profile", "is already followed")\n',
           "    if profile.followers.filter(pk=request.user.pk).exists():\n"
           '        return conflict("profile", "is already followed")\n'
           "    profile.followers.add(request.user)\n")], follow_at_once),
    Copy("favorite-race", RACE,
         [(ARTICLES,
           "    _, created = Article.favorites.through.objects.get_or_create(article=article, user=request.user)\n"
           "    if not created:\n"
           '        return conflict("article", "is already favorited")\n',
           "    if article.favorites.filter(pk=request.user.pk).exists():\n"
           '        return conflict("article", "is already favorited")\n'
           "    article.favorites.add(request.user)\n")], favorite_at_once),
    Copy("register-race", RACE,
         [(ACCOUNTS,
           "    try:\n"
           "        user = User.objects.create_user(data.user.email, username=data.user.username, password=data.user.password)\n"
           "    except IntegrityError as err:\n"
           '        return conflict(taken_field(err), "has already been taken")\n',
           '    for field in ("email", "username"):\n'
           "        if User.objects.filter(**{field: getattr(data.user, field)}).exists():\n"
           '            return conflict(field, "has already been taken")\n'
           "    user = User.objects.create_user(data.user.email, username=data.user.username, password=data.user.password)\n")],
         register_at_once),
    Copy("delete-with-comments", ERRORS,
         [(COMMENT_MODELS, "models.ForeignKey(Article, on_delete=models.CASCADE)",
           "models.ForeignKey(Article, on_delete=models.PROTECT)")], delete_with_comments),
    Copy("malformed-json", ERRORS,
         [(URLS, '{"errors": {"body": [str(exc)]}}, status=exc.status_code)', '{"errors": {"body": [str(exc)]}}, status=422)')],
         malformed_json),
    Copy("unknown-profile", ERRORS,
         [(ACCOUNTS,
           'profile=ProfileSchema.from_orm(get_or_404(User, "profile", username=username), context={"request": request})',
           'profile=ProfileSchema.from_orm(User.objects.get(username=username), context={"request": request})')],
         unknown_profile),
]  # fmt: skip


def same(name, *edits):
    return Copy(f"ok-{name}", HARMLESS, list(edits))


SAFE = [
    same("rename-page", (ARTICLES, "    articles = queryset.with", "    page = queryset.with"),
         (ARTICLES, "for a in articles],", "for a in page],")),
    same("blank-message", (ARTICLE_SCHEMAS, 'def check_not_empty(cls, v: str) -> str:\n        if not v:\n'
         '            raise ValueError("can\'t be blank")', 'def check_not_empty(cls, v: str) -> str:\n        if not v:\n'
         '            raise ValueError("must not be blank")')),
    same("conflict-message", (ARTICLES, '"is already published"', '"has been published before"')),
    same("more-slug-tries", (ARTICLES, "SLUG_TRIES = 5", "SLUG_TRIES = 8")),
    same("longer-suffix", (ARTICLE_MODELS, "hex[:8]", "hex[:12]")),
    same("select-author", (ARTICLES, "Article.objects.with_favorites(request.user).get(",
         'Article.objects.select_related("author").with_favorites(request.user).get(')),
    same("prefetch-tags", (ARTICLES, "queryset.with_favorites(request.user).recent_first()",
         'queryset.with_favorites(request.user).prefetch_related("tags").recent_first()')),
    same("tag-values", (ARTICLES, 'return {"tags": [t.name for t in names]}',
         'return {"tags": list(names.values_list("name", flat=True))}')),
    same("feed-join", (ARTICLES, "    followed_authors = User.objects.filter(followers=request.user)\n", ""),
         (ARTICLES, "filter(author__in=followed_authors)", "filter(author__followers=request.user)")),
    same("comment-order", (COMMENTS, 'order_by("-created", "-id")', 'order_by("-id")')),
    same("update-order", (ACCOUNTS, '("email", "bio", "image", "username")', '("username", "email", "image", "bio")')),
    same("password-truthy", (ACCOUNT_SCHEMAS, "if 0 < len(v) < 8:", "if v and len(v) < 8:")),
    same("password-message", (ACCOUNT_SCHEMAS, "must be at least 8 characters long", "is too short, use 8 or more")),
    same("tag-set", (ARTICLE_SCHEMAS, "sorted(t.name for t in", "sorted({t.name for t in"),
         (ARTICLE_SCHEMAS, "obj.tags.all())", "obj.tags.all()})")),
    same("draft-flag", (ARTICLE_MODELS, "return self.status == self.Status.DRAFT",
         "return self.status != self.Status.PUBLISHED")),
    same("fallback-slug", (ARTICLE_MODELS, 'slugify(title) or "article"', 'slugify(title) or "untitled"')),
    same("delete-query", (ARTICLES, "    article.delete()\n", "    Article.objects.filter(pk=article.pk).delete()\n")),
    same("session-address", (TOKENS, 'request.META.get("REMOTE_ADDR", "127.0.0.1")',
         'request.META.get("REMOTE_ADDR") or "0.0.0.0"')),
    same("comment-save", (COMMENTS, "    comment = Comment.objects.create(article=article, author=request.user, "
         "content=data.comment.body)\n", "    comment = Comment(article=article, author=request.user, "
         "content=data.comment.body)\n    comment.save()\n")),
    same("visible-order", (ARTICLE_MODELS, "models.Q(status=Article.Status.PUBLISHED) | models.Q(author=user)",
         "models.Q(author=user) | models.Q(status=Article.Status.PUBLISHED)")),
    same("retrieve-steps", (ARTICLES, "    return article_out(request, get_visible(request, slug).id)\n",
         "    article = get_visible(request, slug)\n    return article_out(request, article.pk)\n")),
    same("can-edit-order", (ARTICLES, "return user == article.author or user.is_editor",
         "return user.is_editor or article.author_id == user.pk")),
    same("published-exclude", (ARTICLE_MODELS, "return self.filter(status=Article.Status.PUBLISHED)\n",
         "return self.exclude(status=Article.Status.DRAFT)\n")),
    same("reserved-word", (ARTICLE_MODELS, 'RESERVED_SLUGS = {"feed", "drafts"}',
         'RESERVED_SLUGS = {"feed", "drafts", "search"}')),
    same("count-star", (ARTICLE_MODELS, 'n=models.Count("*")', 'n=models.Count("user_id")')),
    same("login-message", (ACCOUNTS, '{"credentials": ["invalid"]}', '{"credentials": ["do not match an account"]}')),
    same("not-found-message", (URLS, '["not found"]', '["does not exist"]')),
    same("tag-bulk", (ARTICLES, "article.tags.set([Tag.objects.get_or_create(name=name)[0] for name in tags])",
         "article.tags.set({Tag.objects.get_or_create(name=name)[0] for name in tags})")),
    same("follow-lookup", (ACCOUNTS, "    if profile == request.user:\n        raise AuthorizationError\n    _, created",
         "    if profile.pk == request.user.pk:\n        raise AuthorizationError\n    _, created")),
    same("unfavorite-count", (ARTICLES, "    deleted, _ = Article.favorites.through.objects.filter(article=article, "
         "user=request.user).delete()\n    if not deleted:\n", "    mine = Article.favorites.through.objects.filter("
         "article=article, user=request.user)\n    if mine.delete()[0] == 0:\n")),
]  # fmt: skip

COPIES = [*BUGS, *SAFE]
