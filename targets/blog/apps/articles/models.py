import uuid
from typing import Self

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.db import models
from django.db.models.functions import Coalesce
from django.utils.text import slugify

User = get_user_model()

# Paths under /api/articles/ that a slug must not shadow
RESERVED_SLUGS = {"feed", "drafts"}


class Tag(models.Model):
    name = models.CharField(max_length=100, unique=True)

    def __str__(self) -> str:
        return self.name


class ArticleQuerySet(models.QuerySet):
    def with_favorites(self, user: AnonymousUser | User) -> Self:
        favorites = Article.favorites.through.objects.filter(article_id=models.OuterRef("pk"))
        count = favorites.order_by().values("article_id").annotate(n=models.Count("*")).values("n")
        return self.annotate(
            num_favorites=Coalesce(models.Subquery(count, output_field=models.IntegerField()), 0),
            is_favorite=(
                models.Exists(favorites.filter(user_id=user.id))
                if user.is_authenticated
                else models.Value(False, output_field=models.BooleanField())
            ),
        )

    def published(self) -> Self:
        return self.filter(status=Article.Status.PUBLISHED)

    def visible_to(self, user: AnonymousUser | User) -> Self:
        if not user.is_authenticated:
            return self.published()
        if user.is_editor:
            return self
        return self.filter(models.Q(status=Article.Status.PUBLISHED) | models.Q(author=user))

    def recent_first(self) -> Self:
        return self.order_by("-created", "-id")


ArticleManager = models.Manager.from_queryset(ArticleQuerySet)


class Article(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft"
        PUBLISHED = "published"

    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    title = models.CharField(max_length=150, blank=False)
    summary = models.TextField(blank=True)
    content = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PUBLISHED)

    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    tags = models.ManyToManyField(Tag, blank=True)
    favorites = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="favorites")
    slug = models.SlugField(unique=True, max_length=255)

    objects = ArticleManager()

    def set_title(self, title: str) -> None:
        if title == self.title:
            return
        self.title = title
        base = slugify(title) or "article"
        taken = base in RESERVED_SLUGS or Article.objects.filter(slug=base).exclude(pk=self.pk).exists()
        self.slug = f"{base}-{uuid.uuid4().hex[:8]}" if taken else base

    @property
    def is_draft(self) -> bool:
        return self.status == self.Status.DRAFT
