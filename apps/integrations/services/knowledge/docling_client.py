"""HTTP client for docling-serve (checked against v1.40.0).

Conversion is asynchronous: ``submit`` returns a task id, ``status`` is polled,
then ``result`` returns Markdown. The server keeps tasks in memory, so a restart
forgets them, and it removes a result shortly after it is first read.

A failed conversion still polls as ``success``. Only the result says whether it
worked.
"""

from typing import Any, Literal

import httpx
from django.conf import settings

from apps.common.db import release_db_connection
from apps.integrations.services.knowledge.formats import KnowledgeFormat

TaskState = Literal["pending", "started", "success", "failure"]

_TIMEOUT_SECONDS = 30.0
# Status checks are frequent and each holds a Celery slot, which the outbox and
# voice events share.
_STATUS_TIMEOUT_SECONDS = 5.0
_MARKDOWN_SUFFIXES = (".md", ".markdown")


class DoclingNotConfigured(Exception):
    """No ``DOCLING_SERVE_URL``."""


class DoclingUnavailable(Exception):
    """The server could not answer. Worth trying again."""


class DoclingBusy(DoclingUnavailable):
    """A status check got no answer in time. The server is likely converting."""


class DoclingRejected(Exception):
    """The request or the document was refused. Retrying will not help."""


class DoclingTaskLost(Exception):
    """The server no longer knows the task."""


class DoclingClient:
    def __init__(self, *, base_url: str, api_key: str) -> None:
        self._base_url = base_url.rstrip("/")
        self._headers = {"X-Api-Key": api_key} if api_key else {}

    async def submit(self, *, filename: str, data: bytes, fmt: KnowledgeFormat) -> str:
        name = filename or f"upload{fmt.extensions[0]}"
        # The server picks a parser from the name: text and the Markdown
        # variants must look like Markdown.
        if fmt.docling_format == "md" and not name.lower().endswith(_MARKDOWN_SUFFIXES):
            name = f"{name}.md"

        response = await self._send(
            "POST",
            "/v1/convert/file/async",
            files={"files": (name, data)},
            data={
                "from_formats": fmt.docling_format,
                "to_formats": "md",
                # PDF OCR stays off. Images have no text without it.
                "do_ocr": "true" if fmt.image else "false",
                "image_export_mode": "placeholder",
                "target_type": "inbody",
            },
        )

        task_id = self._body(response).get("task_id")
        if not task_id:
            raise DoclingUnavailable("docling-serve returned no task id.")

        return str(task_id)

    async def status(self, task_id: str) -> TaskState:
        try:
            response = await self._send(
                "GET", f"/v1/status/poll/{task_id}", timeout=_STATUS_TIMEOUT_SECONDS
            )
        except DoclingUnavailable as exc:
            if isinstance(exc.__cause__, httpx.ReadTimeout):
                raise DoclingBusy("docling-serve did not answer in time.") from exc
            raise

        state = self._body(response, task=True).get("task_status")
        if state in ("pending", "started", "failure"):
            return state
        if not state:
            raise DoclingUnavailable("docling-serve returned no task status.")

        return "success"

    async def result(self, task_id: str) -> str:
        response = await self._send("GET", f"/v1/result/{task_id}")
        body = self._body(response, task=True)
        if body.get("status") != "success":
            errors = "; ".join(
                str(error.get("error_message", ""))
                for error in body.get("errors") or []
            )
            raise DoclingRejected(errors or f"Conversion {body.get('status')}.")

        return str((body.get("document") or {}).get("md_content") or "")

    async def _send(
        self,
        method: str,
        path: str,
        *,
        timeout: float = _TIMEOUT_SECONDS,
        **kwargs: Any,
    ) -> httpx.Response:
        await release_db_connection()
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                return await client.request(
                    method, f"{self._base_url}{path}", headers=self._headers, **kwargs
                )
        except httpx.HTTPError as exc:
            raise DoclingUnavailable(f"docling-serve is unreachable: {exc}") from exc

    @staticmethod
    def _body(response: httpx.Response, *, task: bool = False) -> dict[str, Any]:
        """Read an answer from the converter, or raise what to do about it.

        Lost: submit the file again. Unavailable: try later. Rejected: the file is at
        fault and trying again will not help.
        """

        code = response.status_code
        if task and code == 404:
            raise DoclingTaskLost("docling-serve does not know this task.")
        if code == 429 or code >= 500:
            raise DoclingUnavailable(f"docling-serve returned {code}.")
        if code >= 400:
            raise DoclingRejected(f"docling-serve returned {code}.")

        try:
            body = response.json()
        except ValueError as exc:
            raise DoclingUnavailable("docling-serve returned non-JSON.") from exc

        if not isinstance(body, dict):
            raise DoclingUnavailable("docling-serve returned an unexpected body.")

        return body


def build_docling_client() -> DoclingClient:
    url = getattr(settings, "DOCLING_SERVE_URL", "") or ""
    if not url:
        raise DoclingNotConfigured("DOCLING_SERVE_URL is not set.")

    return DoclingClient(
        base_url=url, api_key=getattr(settings, "DOCLING_SERVE_API_KEY", "") or ""
    )
