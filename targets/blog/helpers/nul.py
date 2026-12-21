import json

from django.http import JsonResponse


def has_nul(value: object) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(has_nul(k) or has_nul(v) for k, v in value.items())
    return isinstance(value, list) and any(map(has_nul, value))


class RejectNulMiddleware:
    """PostgreSQL cannot store the NUL character in text"""

    def __init__(self, get_response) -> None:
        self.get_response = get_response

    def __call__(self, request):
        found = has_nul(request.path) or has_nul(list(request.GET.values()))
        if not found and b"\\u0000" in request.body:
            try:
                found = has_nul(json.loads(request.body))
            except ValueError:
                pass  # the API answers malformed JSON itself
        if found:
            return JsonResponse({"errors": {"body": ["contains a NUL character"]}}, status=422)
        return self.get_response(request)
