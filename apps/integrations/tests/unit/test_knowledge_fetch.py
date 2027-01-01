"""URL imports are downloaded by the API, behind the egress guard."""

import httpx
import pytest
import respx

from apps.integrations.services.knowledge.fetch import (
    FetchBlocked,
    FetchFailed,
    FileTooLarge,
    fetch_document,
)
from apps.integrations.services.knowledge.formats import MAX_UPLOAD_BYTES

pytestmark = pytest.mark.unit

# A literal public address, so the guard needs no DNS lookup.
PUBLIC = "https://93.184.216.34"


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/x",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.5/internal",
        "https://localhost/x",
        "http://93.184.216.34/plain-http",
        "file:///etc/passwd",
        "https://93.184.216.34:notaport/x",
    ],
)
@respx.mock
async def test_blocked_destinations_are_never_requested(url):
    with pytest.raises(FetchBlocked):
        await fetch_document(url)
    assert respx.calls.call_count == 0


@respx.mock
async def test_redirect_to_a_private_address_is_not_followed():
    respx.get(f"{PUBLIC}/go").mock(
        return_value=httpx.Response(302, headers={"location": "https://127.0.0.1/s"})
    )

    with pytest.raises(FetchBlocked):
        await fetch_document(f"{PUBLIC}/go")

    assert respx.calls.call_count == 1


@respx.mock
async def test_three_redirects_are_followed():
    for step in range(3):
        respx.get(f"{PUBLIC}/{step}").mock(
            return_value=httpx.Response(302, headers={"location": f"/{step + 1}"})
        )

    respx.get(f"{PUBLIC}/3").mock(
        return_value=httpx.Response(
            200, text="done", headers={"content-type": "text/plain"}
        )
    )

    assert (await fetch_document(f"{PUBLIC}/0")).data == b"done"


@respx.mock
async def test_a_fourth_redirect_is_refused():
    respx.get(f"{PUBLIC}/loop").mock(
        return_value=httpx.Response(302, headers={"location": "/loop"})
    )

    with pytest.raises(FetchFailed):
        await fetch_document(f"{PUBLIC}/loop")

    assert respx.calls.call_count == 4


@respx.mock
async def test_oversized_body_is_cut_off_even_with_a_false_content_length():
    pulled: list[int] = []

    async def endless():
        while True:
            pulled.append(1)
            yield b"x" * (1024 * 1024)

    respx.get(f"{PUBLIC}/big.pdf").mock(
        return_value=httpx.Response(
            200, headers={"content-length": "10"}, content=endless()
        )
    )

    with pytest.raises(FileTooLarge):
        await fetch_document(f"{PUBLIC}/big.pdf")

    assert len(pulled) == MAX_UPLOAD_BYTES // (1024 * 1024) + 1


@pytest.mark.parametrize(
    ("path", "mime", "expected"),
    [
        ("/help/refund.html", "text/html", "refund.html"),
        ("/help/refund", "text/html; charset=utf-8", "refund.html"),
        ("/", "text/html", "document.html"),
        ("/report.pdf?sig=abc", "application/octet-stream", "report.pdf"),
        ("/download.php", "application/pdf", "download.php.pdf"),
    ],
)
@respx.mock
async def test_filename_carries_an_extension_the_converter_knows(path, mime, expected):
    respx.get(url__startswith=PUBLIC).mock(
        return_value=httpx.Response(
            200, content=b"body", headers={"content-type": mime}
        )
    )

    document = await fetch_document(f"{PUBLIC}{path}")
    assert document.filename == expected
    assert document.data == b"body"


@respx.mock
async def test_error_status_and_transport_errors_are_fetch_failures():
    respx.get(f"{PUBLIC}/missing").mock(return_value=httpx.Response(404))
    respx.get(f"{PUBLIC}/down").mock(side_effect=httpx.ConnectError("down"))

    with pytest.raises(FetchFailed):
        await fetch_document(f"{PUBLIC}/missing")

    with pytest.raises(FetchFailed):
        await fetch_document(f"{PUBLIC}/down")
