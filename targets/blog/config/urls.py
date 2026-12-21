from django.http import Http404, HttpRequest, HttpResponse
from django.urls import path
from jwt_ninja.errors import APIError
from ninja import NinjaAPI
from ninja.errors import AuthorizationError, HttpError, ValidationError

from helpers.exceptions import ResourceNotFound

api = NinjaAPI(title="Blog API")


@api.exception_handler(ValidationError)
def validation_error_handler(request: HttpRequest, exc: ValidationError) -> HttpResponse:
    errors: dict[str, list[str]] = {}
    for error in exc.errors:
        # ("body", "data", "article", "tagList", 0) or ("query", "limit")
        loc = error["loc"]
        if "_Empty" in loc:
            continue  # the same value already failed as a string
        field = str(loc[3] if len(loc) > 3 else loc[-1])
        msg = "can't be blank" if error.get("type") == "missing" else error.get("msg", "")
        errors.setdefault(field, []).append(msg.removeprefix("Value error, "))
    return api.create_response(request, {"errors": errors}, status=422)


def _resource_from_path(path: str) -> str:
    if "/comments/" in path:
        return "comment"
    if "/profiles/" in path:
        return "profile"
    if "/articles/" in path:
        return "article"
    return "resource"


@api.exception_handler(Http404)
def not_found_handler(request: HttpRequest, exc: Http404) -> HttpResponse:
    resource = exc.resource if isinstance(exc, ResourceNotFound) else _resource_from_path(request.path)
    return api.create_response(request, {"errors": {resource: ["not found"]}}, status=404)


@api.exception_handler(AuthorizationError)
def authorization_error_handler(request: HttpRequest, exc: AuthorizationError) -> HttpResponse:
    return api.create_response(request, {"errors": {_resource_from_path(request.path): ["forbidden"]}}, status=403)


@api.exception_handler(APIError)
def token_error_handler(request: HttpRequest, exc: APIError) -> HttpResponse:
    return api.create_response(request, {"errors": {"token": ["is invalid"]}}, status=401)


@api.exception_handler(HttpError)
def http_error_handler(request: HttpRequest, exc: HttpError) -> HttpResponse:
    if exc.status_code == 401:
        return api.create_response(request, {"errors": {"token": ["is missing"]}}, status=401)
    return api.create_response(request, {"errors": {"body": [str(exc)]}}, status=exc.status_code)


api.add_router("/api", "accounts.api.router")
api.add_router("/api", "articles.api.router")
api.add_router("/api", "comments.api.router")

urlpatterns = [path("", api.urls)]
