"""Ten bugs used while building. Never scored."""

from teruji.exam import Copy

ARTICLES, ARTICLE_SCHEMAS, ARTICLE_MODELS = (f"apps/articles/{n}.py" for n in ("api", "schemas", "models"))
ACCOUNTS, COMMENTS = "apps/accounts/api.py", "apps/comments/api.py"


def draft_leak(api):
    slug = api.article(status="draft")["slug"]
    for user in ("bob", None):
        assert api(user, "GET", f"/articles/{slug}").status == 404
        assert api(user, "GET", f"/articles/{slug}/comments").status == 404
    assert api("erin", "GET", f"/articles/{slug}").status == 200


def limit_zero(api):
    for path in ("/articles", "/articles/feed", "/articles/drafts"):
        assert api("alice", "GET", f"{path}?limit=0").status == 422, path
        assert api("alice", "GET", f"{path}?limit=1").status == 200, path


def publish_race(api):
    slug = api.article(status="draft")["slug"]
    assert api.race(12, "alice", "POST", f"/articles/{slug}/publish") == [200] + [409] * 11


def taken_on_update(api):
    for field, value in (("email", "alice@example.com"), ("username", "alice")):
        reply = api("bob", "PUT", "/user", {"user": {field: value}})
        assert reply.status == 409 and field in reply.body["errors"], reply


def tag_order(api):
    slug = api.article(tagList=["pear", "apple", "fig"])["slug"]
    assert api(None, "GET", f"/articles/{slug}").body["article"]["tagList"] == ["apple", "fig", "pear"]


def draft_comments(api):
    slug = api.article(status="draft")["slug"]
    assert api("bob", "GET", f"/articles/{slug}/comments").status == 404
    assert api(None, "GET", f"/articles/{slug}/comments").status == 404
    assert api("alice", "GET", f"/articles/{slug}/comments").status == 200


def self_follow(api):
    assert api("alice", "POST", "/profiles/alice/follow").status == 403
    assert api("bob", "POST", "/profiles/alice/follow").status == 200


def slug_race(api):
    slugs = api.race(8, "alice", "POST", "/articles", {"article": {"title": "Same", "description": "a", "body": "b"}})
    assert slugs == [201] * 8


def missing_tags_kept(api):
    slug = api.article(tagList=["one"])["slug"]
    article = api("alice", "PUT", f"/articles/{slug}", {"article": {"body": "New"}}).body["article"]
    assert article["tagList"] == ["one"]
    article = api("alice", "PUT", f"/articles/{slug}", {"article": {"tagList": []}}).body["article"]
    assert article["tagList"] == []


def author_filter(api):
    api.article(title="One", tagList=["x"])
    api.article("bob", title="Two", tagList=["x"])
    api.article("bob", title="Three")
    body = api(None, "GET", "/articles?tag=x&author=bob").body
    assert [a["title"] for a in body["articles"]] == ["Two"] and body["articlesCount"] == 1


COPIES = [
    Copy(
        "draft-leak", "permission",
        [(ARTICLES, "get_or_404(Article.objects.visible_to(request.user), ", "get_or_404(Article.objects.all(), ")],
        draft_leak, added=True,
    ),
    Copy("limit-zero", "validation", [(ARTICLES, "Query(20, ge=1, le=100)", "Query(20, ge=0, le=100)")], limit_zero),
    Copy(
        "publish-race", "simultaneous",
        [(
            ARTICLES,
            "    drafts = Article.objects.filter(pk=article.pk, status=Article.Status.DRAFT)\n"
            "    if not drafts.update(status=Article.Status.PUBLISHED):\n"
            '        return conflict("article", "is already published")\n',
            "    if not article.is_draft:\n"
            '        return conflict("article", "is already published")\n'
            "    article.status = Article.Status.PUBLISHED\n"
            "    article.save()\n",
        )],
        publish_race, added=True,
    ),
    Copy(
        "taken-on-update", "error handling",
        [(
            ACCOUNTS,
            "    try:\n        request.user.save()\n    except IntegrityError as err:\n"
            '        return conflict(taken_field(err), "has already been taken")\n',
            "    request.user.save()\n",
        )],
        taken_on_update,
    ),
    Copy(
        "tag-order", "data",
        [(ARTICLE_SCHEMAS, "sorted(t.name for t in obj.tags.all())", "[t.name for t in obj.tags.all()]")], tag_order,
    ),
    Copy(
        "draft-comments", "permission",
        [(
            COMMENTS,
            "def list_comments(request, slug: str) -> dict[str, Any]:\n    article = get_visible(request, slug)\n",
            "def list_comments(request, slug: str) -> dict[str, Any]:\n"
            '    article = get_or_404(Article, "article", slug=slug)\n',
        ), (COMMENTS, "from articles.api import get_visible\n",
            "from articles.api import get_visible\nfrom articles.models import Article\n")],
        draft_comments, added=True,
    ),
    Copy(
        "self-follow", "permission",
        [(
            ACCOUNTS,
            "        raise AuthorizationError\n    _, created = ",
            '        return conflict("profile", "is yourself")\n    _, created = ',
        )],
        self_follow,
    ),
    Copy("slug-race", "simultaneous", [(ARTICLES, "SLUG_TRIES = 5", "SLUG_TRIES = 1")], slug_race),
    Copy(
        "missing-tags", "data",
        [(ARTICLES, 'changes.pop("tags", EMPTY)', 'changes.pop("tags", [])')], missing_tags_kept,
    ),
    Copy(
        "author-filter", "validation",
        [(
            ARTICLES,
            "queryset.filter(author__username=author) if author",
            "Article.objects.published().filter(author__username=author) if author",
        )],
        author_filter,
    ),
]  # fmt: skip
