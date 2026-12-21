from datetime import datetime
from typing import Annotated, Literal

from accounts.schemas import ProfileSchema
from ninja import Field, ModelSchema, Schema
from pydantic import SerializeAsAny, field_validator

from articles.models import Article
from helpers.empty import EMPTY

Title = Annotated[str, Field(max_length=150)]
TagName = Annotated[str, Field(min_length=1, max_length=100)]


class ArticleOutSchema(ModelSchema):
    description: str = Field(alias="summary")
    body: str = Field(alias="content")
    createdAt: datetime = Field(alias="created")
    updatedAt: datetime = Field(alias="updated")
    favorited: bool
    favoritesCount: int
    author: ProfileSchema
    tagList: list[str]

    class Meta:
        model = Article
        fields = ["slug", "title", "status"]

    @staticmethod
    def resolve_favorited(obj: Article) -> bool:
        return obj.is_favorite

    @staticmethod
    def resolve_favoritesCount(obj: Article) -> int:
        return obj.num_favorites

    @staticmethod
    def resolve_tagList(obj: Article) -> list[str]:
        return sorted(t.name for t in obj.tags.all())


class ArticleListOutSchema(ArticleOutSchema):
    body: str = Field(alias="content", exclude=True)


class ArticleInCreateSchema(Schema):
    title: Title
    summary: str = Field(alias="description")
    content: str = Field(alias="body")
    status: Literal["draft", "published"] = "published"
    tags: SerializeAsAny[list[TagName]] = Field(EMPTY, alias="tagList")

    @field_validator("content", "summary", "title")
    @classmethod
    def check_not_empty(cls, v: str) -> str:
        if not v:
            raise ValueError("can't be blank")
        return v


class ArticleCreateSchema(Schema):
    article: ArticleInCreateSchema


class ArticleInPartialUpdateSchema(Schema):
    title: Title | None = None
    summary: str | None = Field(None, alias="description")
    content: str | None = Field(None, alias="body")
    tags: SerializeAsAny[list[TagName]] = Field(EMPTY, alias="tagList")

    @field_validator("content", "summary", "title")
    @classmethod
    def check_not_empty(cls, v: str | None) -> str | None:
        if not v:
            raise ValueError("can't be blank")
        return v


class ArticlePartialUpdateSchema(Schema):
    article: ArticleInPartialUpdateSchema
