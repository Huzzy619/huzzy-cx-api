"""The docling-serve client, against responses recorded from v1.40.0."""

import json
from pathlib import Path

import httpx
import pytest
import respx
from django.test import override_settings

from apps.integrations.services.knowledge.docling_client import (
    DoclingBusy,
    DoclingClient,
    DoclingNotConfigured,
    DoclingRejected,
    DoclingTaskLost,
    DoclingUnavailable,
    build_docling_client,
)
from apps.integrations.services.knowledge.formats import (
    KNOWLEDGE_FORMATS,
    resolve_format,
)

pytestmark = pytest.mark.unit

BASE = "http://docling.test:5001"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "docling"
# InputFormat values published by docling-serve v1.40.0 that we rely on.
ACCEPTED = {
    "pdf",
    "docx",
    "pptx",
    "xlsx",
    "odt",
    "ods",
    "odp",
    "html",
    "md",
    "csv",
    "asciidoc",
    "latex",
    "epub",
    "email",
    "calendar",
    "image",
}


def recorded(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def client() -> DoclingClient:
    return DoclingClient(base_url=f"{BASE}/", api_key="secret-key")


def form_fields(request: httpx.Request) -> dict[str, str]:
    """Plain fields of a multipart body, plus the uploaded file's name."""

    boundary = request.headers["content-type"].split("boundary=")[1].encode()
    fields: dict[str, str] = {}
    for part in request.content.split(b"--" + boundary):
        if b"\r\n\r\n" not in part:
            continue

        head, body = part.split(b"\r\n\r\n", 1)
        name = head.split(b'name="')[1].split(b'"')[0].decode()

        if b'filename="' in head:
            fields["filename"] = head.split(b'filename="')[1].split(b'"')[0].decode()
        else:
            fields[name] = body.removesuffix(b"\r\n").decode()

    return fields


def test_every_allowed_format_is_one_the_server_accepts():
    assert {row.docling_format for row in KNOWLEDGE_FORMATS} <= ACCEPTED


@pytest.mark.parametrize(
    ("filename", "sent_name", "from_format", "do_ocr"),
    [
        ("policy.pdf", "policy.pdf", "pdf", "false"),
        ("scan.PNG", "scan.PNG", "image", "true"),
        ("notes.txt", "notes.txt.md", "md", "false"),
        ("report.qmd", "report.qmd.md", "md", "false"),
        ("readme.md", "readme.md", "md", "false"),
    ],
)
@respx.mock
async def test_submit_sends_the_file_and_options(
    filename, sent_name, from_format, do_ocr
):
    route = respx.post(f"{BASE}/v1/convert/file/async").mock(
        return_value=httpx.Response(200, json=recorded("pdf")["submit"]["body"])
    )
    task_id = await client().submit(
        filename=filename, data=b"bytes", fmt=resolve_format(filename=filename)
    )
    assert task_id == recorded("pdf")["submit"]["body"]["task_id"]
    request = route.calls.last.request
    assert request.headers["x-api-key"] == "secret-key"

    assert form_fields(request) == {
        "filename": sent_name,
        "from_formats": from_format,
        "to_formats": "md",
        "do_ocr": do_ocr,
        # Without this, pictures come back as base64 inside the Markdown.
        "image_export_mode": "placeholder",
        "target_type": "inbody",
    }


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(401, json={"detail": "Unauthorized"}), DoclingRejected),
        (httpx.Response(422, json={"detail": []}), DoclingRejected),
        (httpx.Response(429), DoclingUnavailable),
        (httpx.Response(503), DoclingUnavailable),
        (httpx.Response(200, text="<html>"), DoclingUnavailable),
        (httpx.Response(200, json={}), DoclingUnavailable),
    ],
)
@respx.mock
async def test_submit_errors(response, error):
    respx.post(f"{BASE}/v1/convert/file/async").mock(return_value=response)
    with pytest.raises(error):
        await client().submit(
            filename="a.pdf", data=b"x", fmt=resolve_format(filename="a.pdf")
        )


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout])
@respx.mock
async def test_an_unreachable_server_is_unavailable(failure):
    respx.get(f"{BASE}/v1/status/poll/t1").mock(side_effect=failure("down"))
    with pytest.raises(DoclingUnavailable):
        await client().status("t1")


@respx.mock
async def test_a_slow_status_check_gives_up_quickly_and_means_busy():
    route = respx.get(f"{BASE}/v1/status/poll/t1").mock(
        side_effect=httpx.ReadTimeout("slow")
    )

    with pytest.raises(DoclingBusy):
        await client().status("t1")

    # Each check holds a Celery slot, so it must not wait the full 30 seconds.
    assert route.calls.last.request.extensions["timeout"]["read"] == 5.0


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ConnectTimeout])
@respx.mock
async def test_a_server_that_cannot_be_reached_is_not_merely_busy(failure):
    respx.get(f"{BASE}/v1/status/poll/t1").mock(side_effect=failure("down"))

    with pytest.raises(DoclingUnavailable) as caught:
        await client().status("t1")

    assert not isinstance(caught.value, DoclingBusy)


@pytest.mark.parametrize(
    ("reported", "expected"),
    [
        ("pending", "pending"),
        ("started", "started"),
        ("failure", "failure"),
        ("success", "success"),
        # Any other finished state is decided by the result itself.
        ("partial_success", "success"),
    ],
)
@respx.mock
async def test_status(reported, expected):
    respx.get(f"{BASE}/v1/status/poll/t1").mock(
        return_value=httpx.Response(200, json={"task_status": reported})
    )
    assert await client().status("t1") == expected


@respx.mock
async def test_unknown_task_is_lost():
    for path, name in (("status/poll", "unknown_status"), ("result", "unknown_result")):
        saved = recorded(name)
        respx.get(f"{BASE}/v1/{path}/t1").mock(
            return_value=httpx.Response(saved["code"], json=saved["body"])
        )

    with pytest.raises(DoclingTaskLost):
        await client().status("t1")

    with pytest.raises(DoclingTaskLost):
        await client().result("t1")


@respx.mock
async def test_result_returns_markdown():
    saved = recorded("pdf")["result"]
    respx.get(f"{BASE}/v1/result/t1").mock(
        return_value=httpx.Response(200, json=saved["body"])
    )
    assert (await client().result("t1")).startswith("Refund Policy")


@pytest.mark.parametrize("name", ["pdf_101_pages", "corrupt_pdf"])
@respx.mock
async def test_a_failed_conversion_polls_as_success_but_is_rejected(name):
    saved = recorded(name)
    assert saved["poll"]["body"]["task_status"] == "success"
    respx.get(f"{BASE}/v1/result/t1").mock(
        return_value=httpx.Response(200, json=saved["result"]["body"])
    )

    with pytest.raises(DoclingRejected) as caught:
        await client().result("t1")

    assert saved["result"]["body"]["errors"][0]["error_message"][:40] in str(
        caught.value
    )


@respx.mock
async def test_partial_text_is_rejected():
    body = {"status": "partial_success", "document": {"md_content": "half"}}
    respx.get(f"{BASE}/v1/result/t1").mock(return_value=httpx.Response(200, json=body))

    with pytest.raises(DoclingRejected):
        await client().result("t1")


@override_settings(DOCLING_SERVE_URL="")
def test_without_a_url_the_client_is_not_configured():
    with pytest.raises(DoclingNotConfigured):
        build_docling_client()
