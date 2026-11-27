"""Download a knowledge URL ourselves, so the egress guard applies to it.

The converter only ever receives bytes. Every hop, including each redirect, is
checked before it is requested. A DNS answer can still change between the
check and the connection, as with the other guarded calls.
"""

from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import unquote, urljoin, urlparse

import httpx

from apps.common.db import release_db_connection
from apps.common.exceptions import ValidationError
from apps.integrations.services.egress import assert_egress_allowed
from apps.integrations.services.knowledge_formats import (
    MAX_UPLOAD_BYTES,
    resolve_format,
)

_MAX_REDIRECTS = 3
_TIMEOUT_SECONDS = 30.0


class FetchBlocked(ValidationError):
    """The destination is not one we are willing to call."""


class FetchFailed(ValidationError):
    """The destination could not be downloaded."""


class FileTooLarge(ValidationError):
    """The body is over the upload limit."""


@dataclass(frozen=True, slots=True)
class FetchedDocument:
    data: bytes
    filename: str
    content_type: str


async def check_url(url: str) -> None:
    """Raise ``FetchBlocked`` unless ``url`` may be requested."""

    try:
        urlparse(url).port  # noqa: B018 - raises on a malformed port
        await assert_egress_allowed(url)
    except (ValidationError, ValueError) as exc:
        raise FetchBlocked("That URL is not allowed. Use a public https URL.") from exc


async def fetch_document(url: str) -> FetchedDocument:
    current = (url or "").strip()
    await release_db_connection()
    try:
        async with httpx.AsyncClient(
            timeout=_TIMEOUT_SECONDS, follow_redirects=False
        ) as client:
            for _hop in range(_MAX_REDIRECTS + 1):
                await check_url(current)
                async with client.stream("GET", current) as response:
                    location = response.headers.get("location")
                    if response.is_redirect and location:
                        current = urljoin(current, location)
                        continue
                    if not response.is_success:
                        raise FetchFailed(f"The URL returned {response.status_code}.")
                    content_type = response.headers.get("content-type", "")
                    return FetchedDocument(
                        data=await _read_capped(response),
                        filename=_filename(current, content_type),
                        content_type=content_type,
                    )
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise FetchFailed("The URL could not be downloaded.") from exc
    raise FetchFailed("The URL redirected too many times.")


async def _read_capped(response: httpx.Response) -> bytes:
    # Count what arrives; Content-Length is only the server's claim.
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body.extend(chunk)
        if len(body) > MAX_UPLOAD_BYTES:
            raise FileTooLarge("File exceeds the 10 MB upload limit.")
    return bytes(body)


def _filename(url: str, content_type: str) -> str:
    name = PurePosixPath(unquote(urlparse(url).path)).name or "document"
    try:
        resolve_format(filename=name)
    except LookupError:
        try:
            fmt = resolve_format(content_type=content_type)
        except LookupError:
            return name
        return f"{name}{fmt.extensions[0]}"
    return name
