from typing import Annotated, Any

from accounts.models import User
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from ninja import Query, Router
from ninja.errors import AuthorizationError

from articles.models import Article, Tag
from articles.schemas import ArticleCreateSchema, ArticleListOutSchema, ArticleOutSchema, ArticlePartialUpdateSchema
from helpers.empty import EMPTY
from helpers.exceptions import conflict, get_or_404
from helpers.jwt_utils import AuthedRequest, TokenAuth

router = Router()

Limit = Annotated[int, Query(20, ge=1, le=100)]
Offset = Annotated[int, Query(0, ge=0, le=2**31 - 1)]

# Two requests can pick the same slug at the same moment. The loser tries again and gets a different one.
SLUG_TRIES = 5


def article_out(request, article_id: int) -> dict[str, Any]:
    article = Article.objects.with_favorites(request.user).get(pk=article_id)
    return {"article": ArticleOutSchema.from_orm(article, context={"request": request})}


def article_page(request, queryset, limit: int, offset: int) -> dict[str, Any]:
    articles = queryset.with_favorites(request.user).recent_first()[offset : offset + limit]
    return {
        "articles": [ArticleListOutSchema.from_orm(a, context={"request": request}) for a in articles],
        "articlesCount": queryset.count(),
    }


def get_visible(request, slug: str) -> Article:
    return get_or_404(Article.objects.visible_to(request.user), "article", slug=slug)


def can_edit(user: User, article: Article) -> bool:
    return user == article.author or user.is_editor


def save_article(article: Article, title: str, tags: Any) -> None:
    for attempt in range(SLUG_TRIES):
        try:
            with transaction.atomic():
                article.set_title(title)
                article.save()
                if tags is not EMPTY and tags != EMPTY:
                    article.tags.set([Tag.objects.get_or_create(name=name)[0] for name in tags])
            return
        except IntegrityError:
            if attempt == SLUG_TRIES - 1:
                raise
            article.title = ""


@router.post("/articles/{slug}/favorite", auth=TokenAuth(), response={200: Any, 404: Any, 409: Any})
def favorite(request: AuthedRequest, slug: str) -> Any:
    article = get_visible(request, slug)
    if article.is_draft:
        return conflict("article", "is a draft")
    _, created = Article.favorites.through.objects.get_or_create(article=article, user=request.user)
    if not created:
        return conflict("article", "is already favorited")
    return article_out(request, article.id)


@router.delete("/articles/{slug}/favorite", auth=TokenAuth(), response={200: Any, 404: Any, 409: Any})
def unfavorite(request: AuthedRequest, slug: str) -> Any:
    article = get_visible(request, slug)
    deleted, _ = Article.favorites.through.objects.filter(article=article, user=request.user).delete()
    if not deleted:
        return conflict("article", "is not favorited")
    return article_out(request, article.id)


@router.post("/articles/{slug}/publish", auth=TokenAuth(), response={200: Any, 403: Any, 404: Any, 409: Any})
def publish(request: AuthedRequest, slug: str) -> Any:
    article = get_visible(request, slug)
    if not can_edit(request.user, article):
        raise AuthorizationError
    drafts = Article.objects.filter(pk=article.pk, status=Article.Status.DRAFT)
    if not drafts.update(status=Article.Status.PUBLISHED):
        return conflict("article", "is already published")
    return article_out(request, article.id)


@router.delete("/articles/{slug}/publish", auth=TokenAuth(), response={200: Any, 403: Any, 404: Any, 409: Any})
def unpublish(request: AuthedRequest, slug: str) -> Any:
    article = get_visible(request, slug)
    if not can_edit(request.user, article):
        raise AuthorizationError
    published = Article.objects.filter(pk=article.pk, status=Article.Status.PUBLISHED)
    if not published.update(status=Article.Status.DRAFT):
        return conflict("article", "is already a draft")
    return article_out(request, article.id)


@router.get("/articles/feed", auth=TokenAuth(), response={200: Any})
def feed(request: AuthedRequest, limit: Limit, offset: Offset) -> dict[str, Any]:
    followed_authors = User.objects.filter(followers=request.user)
    queryset = Article.objects.published().filter(author__in=followed_authors)
    return article_page(request, queryset, limit, offset)


@router.get("/articles/drafts", auth=TokenAuth(), response={200: Any})
def drafts(request: AuthedRequest, limit: Limit, offset: Offset) -> dict[str, Any]:
    queryset = Article.objects.filter(status=Article.Status.DRAFT, author=request.user)
    return article_page(request, queryset, limit, offset)


@router.get("/articles", auth=TokenAuth(pass_even=True), response={200: Any})
def list_articles(
    request,
    limit: Limit,
    offset: Offset,
    tag: str | None = None,
    author: str | None = None,
    favorited: str | None = None,
) -> dict[str, Any]:
    queryset = Article.objects.published()
    queryset = queryset.filter(tags__name=tag) if tag else queryset
    queryset = queryset.filter(author__username=author) if author else queryset
    queryset = queryset.filter(favorites__username=favorited) if favorited else queryset
    return article_page(request, queryset, limit, offset)


@router.post("/articles", auth=TokenAuth(), response={201: Any, 422: Any})
def create_article(request: AuthedRequest, data: ArticleCreateSchema) -> tuple[int, dict[str, Any]]:
    article = Article(
        author=request.user,
        summary=data.article.summary,
        content=data.article.content,
        status=data.article.status,
    )
    save_article(article, data.article.title, data.article.tags)
    return 201, article_out(request, article.id)


@router.get("/articles/{slug}", auth=TokenAuth(pass_even=True), response={200: Any, 404: Any})
def retrieve(request, slug: str) -> dict[str, Any]:
    return article_out(request, get_visible(request, slug).id)


@router.delete("/articles/{slug}", auth=TokenAuth(), response={204: Any, 404: Any, 403: Any, 401: Any})
def destroy(request: AuthedRequest, slug: str) -> HttpResponse:
    article = get_visible(request, slug)
    if request.user != article.author:
        raise AuthorizationError
    article.delete()
    return HttpResponse(status=204)


@router.put("/articles/{slug}", auth=TokenAuth(), response={200: Any, 404: Any, 403: Any, 401: Any})
def update(request: AuthedRequest, slug: str, data: ArticlePartialUpdateSchema) -> dict[str, Any]:
    """Behaves like a PATCH: fields that are left out keep their value"""
    article = get_visible(request, slug)
    if not can_edit(request.user, article):
        raise AuthorizationError
    changes = data.article.dict(exclude_unset=True)
    tags = changes.pop("tags", EMPTY)
    title = changes.pop("title", article.title)
    for attr, value in changes.items():
        setattr(article, attr, value)
    save_article(article, title, tags)
    return article_out(request, article.id)


@router.get("/tags", response={200: Any})
def list_tags(request) -> dict[str, Any]:
    names = Tag.objects.filter(article__status=Article.Status.PUBLISHED).distinct().order_by("name")
    return {"tags": [t.name for t in names]}
