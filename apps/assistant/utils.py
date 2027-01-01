"""Small helpers for the Ask Kora views."""

import hmac

from django.conf import settings
from django.http import HttpRequest, JsonResponse

from apps.common.exceptions import KoraError
from apps.common.security import SecurityContext, resolve_security_context_from_token
from apps.identity.tokens import TokenError

RUNTIME_KEY_HEADER = "HTTP_X_KORA_RUNTIME_KEY"


def json_error(
    status: int, detail: str, retry_after: int | None = None
) -> JsonResponse:
    response = JsonResponse({"detail": detail}, status=status)

    if retry_after is not None:
        response["Retry-After"] = str(retry_after)

    return response


def kora_json_error(error: KoraError) -> JsonResponse:
    """A domain error as the AG-UI view's JSON error response."""

    return json_error(
        error.http_status, error.message, retry_after=error.context.get("retry_after")
    )


def runtime_key_valid(request: HttpRequest) -> bool:
    expected = settings.ASSISTANT_RUNTIME_KEY
    given = request.META.get(RUNTIME_KEY_HEADER, "")
    return bool(expected) and hmac.compare_digest(given.encode(), expected.encode())


async def authenticate_bearer(request: HttpRequest) -> SecurityContext | None:
    """The human user behind the forwarded bearer token, or ``None``."""

    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None

    try:
        context = await resolve_security_context_from_token(
            token=token.strip(), allow_api_keys=False
        )
    except TokenError:
        return None

    # A human user only: service accounts do not chat.
    return context if context.user_id and not context.is_service else None


def thread_owner(request) -> dict:
    """Who a threads route acts for, as service arguments."""

    return {
        "organisation_id": request.auth.organisation_id,
        "user_id": request.auth.user_id,
    }
