"""Talking to a business's own tools: what can go wrong, and how to ask.

Shared by every help desk and CRM. The four errors matter, because they decide
whether something is sent again.
"""

import httpx

from apps.common.db import release_db_connection

_TIMEOUT = httpx.Timeout(20.0, connect=5.0)


class DeliveryError(Exception):
    """``message`` is shown to people, so it is plain and names no secrets."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class RefusedError(DeliveryError):
    """The other side turned this down. Sending it again won't help."""


class SignInRefusedError(DeliveryError):
    """The key or sign-in no longer works. Everything has to wait."""


class UnavailableError(DeliveryError):
    """It was definitely not saved. Safe to send again later."""

    def __init__(self, message: str, *, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class UnclearError(DeliveryError):
    """No clear answer: it may or may not have been saved."""


def check_sign_in_and_limits(
    status: int, name: str, *, sign_in_help: str = "", retry_after: str = ""
) -> None:
    """The two answers that mean the same thing for every request."""

    if status in {401, 403}:
        raise SignInRefusedError(f"{name} refused the sign-in. {sign_in_help}".strip())
    if status == 429:
        raise UnavailableError(
            f"{name} is receiving too many requests.",
            retry_after=int(retry_after) if retry_after.isdigit() else None,
        )


def json_of(response: httpx.Response):
    try:
        return response.json()
    except ValueError:
        return {}


async def ask(name: str, method: str, url: str, **kwargs) -> httpx.Response:
    """Send one request. A request that never left is told apart from a lost answer."""

    await release_db_connection()
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            return await client.request(method, url, **kwargs)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
        raise UnavailableError(f"{name} couldn't be reached.") from exc
    except httpx.HTTPError as exc:
        raise UnclearError(f"{name} didn't answer in time.") from exc
