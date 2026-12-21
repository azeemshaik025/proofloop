from typing import Any

from accounts.models import User
from articles.api import get_visible
from django.db.models import Exists, OuterRef, Value
from django.http import HttpResponse
from ninja import Router
from ninja.errors import AuthorizationError

from comments.models import Comment
from comments.schemas import CommentContainerSchemaIn, CommentOutSchema
from helpers.exceptions import conflict, get_or_404
from helpers.jwt_utils import AuthedRequest, TokenAuth

router = Router()


def _annotate_author_following(queryset, user):
    """Annotate comments with whether the current user follows each author."""
    if user.is_authenticated:
        return queryset.annotate(author_following=Exists(User.objects.filter(pk=OuterRef("author_id"), followers=user)))
    return queryset.annotate(author_following=Value(False))


def comment_out(comment: Comment, following: bool) -> CommentOutSchema:
    comment.author.following = following
    return CommentOutSchema.from_orm(comment)


@router.get("/articles/{slug}/comments", auth=TokenAuth(pass_even=True), response={200: Any, 404: Any})
def list_comments(request, slug: str) -> dict[str, Any]:
    article = get_visible(request, slug)
    comments = Comment.objects.filter(article=article).select_related("author").order_by("-created", "-id")
    comments = _annotate_author_following(comments, request.user)
    return {"comments": [comment_out(c, c.author_following) for c in comments]}


@router.post("/articles/{slug}/comments", auth=TokenAuth(), response={201: Any, 404: Any, 409: Any})
def create_comment(request: AuthedRequest, data: CommentContainerSchemaIn, slug: str) -> Any:
    article = get_visible(request, slug)
    if article.is_draft:
        return conflict("article", "is a draft")
    comment = Comment.objects.create(article=article, author=request.user, content=data.comment.body)
    return 201, {"comment": comment_out(comment, False)}


@router.delete("/articles/{slug}/comments/{comment_id}", auth=TokenAuth(), response={204: None})
def delete_comment(request: AuthedRequest, slug: str, comment_id: int) -> HttpResponse:
    article = get_visible(request, slug)
    comment = get_or_404(Comment, "comment", id=comment_id, article=article)
    if request.user not in (comment.author, article.author) and not request.user.is_editor:
        raise AuthorizationError
    comment.delete()
    return HttpResponse(status=204)
