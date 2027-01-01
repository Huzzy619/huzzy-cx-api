"""Small helpers for the token endpoint, which speaks OAuth rather than Kora's
own error format."""

import base64
import binascii
import hmac
from dataclasses import asdict
from urllib.parse import unquote_plus

from django.conf import settings
from django.http import JsonResponse

from apps.connected_apps.services.connecting import CLIENT_ID
from apps.connected_apps.services.tokens import IssuedTokens


def is_our_server(request) -> bool:
    """Whether the caller holds the MCP server's secret (HTTP Basic)."""

    expected = settings.MCP_CLIENT_SECRET
    scheme, _, encoded = request.headers.get("Authorization", "").partition(" ")
    if not expected or scheme.lower() != "basic":
        return False

    try:
        decoded = base64.b64decode(encoded, validate=True).decode()
    except binascii.Error, UnicodeDecodeError:
        return False

    client_id, _, secret = decoded.partition(":")
    return hmac.compare_digest(
        f"{unquote_plus(client_id)}:{unquote_plus(secret)}".encode(),
        f"{CLIENT_ID}:{expected}".encode(),
    )


def oauth_error(error: str, status: int = 400) -> JsonResponse:
    return _no_store(JsonResponse({"error": error}, status=status))


def tokens_response(issued: IssuedTokens) -> JsonResponse:
    return _no_store(JsonResponse({"token_type": "Bearer", **asdict(issued)}))


def _no_store(response: JsonResponse) -> JsonResponse:
    response["Cache-Control"] = "no-store"
    return response
