"""Small HTTP helpers shared by the SMS, WhatsApp and push providers."""

import logging

import httpx

from apps.common.db import release_db_connection
from apps.notifications.messaging.exceptions import ProviderError

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 10.0


def provider_url(setting: str, default: str) -> str:
    """The provider's endpoint: the ``setting`` override, else its public URL.

    Lets a deployment use a provider's other region, a proxy or a mock server
    without code changes.
    """

    from django.conf import settings

    return getattr(settings, setting, "") or default


def post(
    provider: str,
    url: str,
    *,
    headers: dict | None = None,
    json: dict | None = None,
    data: dict | None = None,
    auth: tuple[str, str] | None = None,
) -> httpx.Response:
    try:
        response = httpx.post(
            url,
            headers=headers or {},
            json=json,
            data=data,
            auth=auth,
            timeout=TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        logger.error("provider transport failed provider=%s", provider)
        raise ProviderError(str(exc)) from exc

    return _check(provider, response)


async def apost(
    provider: str,
    url: str,
    *,
    headers: dict | None = None,
    json: dict | None = None,
    data: dict | None = None,
    auth: tuple[str, str] | None = None,
) -> httpx.Response:
    try:
        await release_db_connection()
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
            request_kwargs: dict = {
                "headers": headers or {},
                "json": json,
                "data": data,
            }

            if auth is not None:
                request_kwargs["auth"] = auth

            response = await client.post(url, **request_kwargs)
    except httpx.HTTPError as exc:
        logger.error("provider transport failed provider=%s", provider)
        raise ProviderError(str(exc)) from exc

    return _check(provider, response)


def _check(provider: str, response: httpx.Response) -> httpx.Response:
    if response.status_code >= 400:
        logger.error(
            "provider rejected provider=%s status=%s",
            provider,
            response.status_code,
        )
        raise ProviderError(f"{provider} {response.status_code}")

    return response


def json_id(response: httpx.Response, *keys: str) -> str:
    try:
        body = response.json()
    except ValueError:
        return ""

    if not isinstance(body, dict):
        return ""

    for key in keys:
        if body.get(key):
            return str(body[key])

    return ""
