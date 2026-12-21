from typing import Any

from django.db.models import Model, QuerySet
from django.http import Http404
from django.shortcuts import get_object_or_404
from psycopg2.errors import UniqueViolation


class ResourceNotFound(Http404):
    def __init__(self, resource: str) -> None:
        self.resource = resource
        super().__init__(f"{resource} not found")


def get_or_404(model_or_qs: type[Model] | QuerySet, resource: str, **kwargs) -> Model:
    try:
        return get_object_or_404(model_or_qs, **kwargs)
    except Http404:
        raise ResourceNotFound(resource) from None


def conflict(field: str, message: str) -> tuple[int, dict[str, Any]]:
    return 409, {"errors": {field: [message]}}


def taken_field(error: Exception) -> str:
    """The column named by a unique violation, such as `username`"""
    if not isinstance(error.__cause__, UniqueViolation):
        raise error
    return error.__cause__.diag.constraint_name.split("_")[2]
