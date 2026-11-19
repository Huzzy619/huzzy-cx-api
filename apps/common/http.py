"""HTTP mapping helpers for Ninja views."""

from ninja.errors import HttpError

from apps.common.exceptions import KoraError


def kora_http(exc: KoraError) -> HttpError:
    """Map a domain ``KoraError`` to a Ninja ``HttpError``."""

    return HttpError(exc.http_status, exc.message)
