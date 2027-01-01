"""The background half of an upload or URL import.

``start_conversion`` hands the file to docling-serve. ``poll_conversion`` is
called until the conversion ends, then saves the Markdown and indexes it. Both
are short, so no Celery worker waits while Docling works, and both are safe to
run twice: they only ever move a document that is still ``pending``.

Every poll touches the row. The sweeper fails documents that stopped being
touched, so one queued behind a long conversion is left alone.
"""

import hashlib
import logging
from datetime import timedelta

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from apps.common.db import atomic_core, release_db_connection
from apps.common.exceptions import ValidationError
from apps.integrations.models import KnowledgeDocument
from apps.integrations.services.knowledge import ingest as knowledge_ingest
from apps.integrations.services.knowledge import storage as knowledge_storage
from apps.integrations.services.knowledge.docling_client import (
    DoclingBusy,
    DoclingNotConfigured,
    DoclingRejected,
    DoclingTaskLost,
    DoclingUnavailable,
    build_docling_client,
)
from apps.integrations.services.knowledge.fetch import (
    FetchBlocked,
    FetchFailed,
    FileTooLarge,
    fetch_document,
)
from apps.integrations.services.knowledge.formats import resolve_format

logger = logging.getLogger(__name__)

# Ends an endless poll even though the heartbeat keeps the row fresh.
MAX_CONVERSION_AGE = timedelta(hours=2)
_FETCH_CODES = {
    FetchBlocked: "FetchBlocked",
    FetchFailed: "FetchFailed",
    FileTooLarge: "FileTooLarge",
}


class Retryable(Exception):
    """A dependency is down. ``code`` is recorded if retries run out."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def start_conversion(document_id) -> str | None:
    """Submit a pending document. Returns the task id to poll, if any."""

    document = await _pending(document_id)
    if document is None:
        return None
    if document.conversion_task_id:
        # Redelivered. Poll the same task rather than submitting again.
        return document.conversion_task_id

    if not document.object_key:
        if not document.source_url or not await _download(document):
            return None

    try:
        client = build_docling_client()
    except DoclingNotConfigured:
        await fail_conversion(document.id, "DoclingNotConfigured")
        return None

    try:
        fmt = resolve_format(
            filename=document.original_filename, content_type=document.content_type
        )
    except LookupError:
        await fail_conversion(document.id, "ConversionFailed")
        return None

    await release_db_connection()

    try:
        data = await sync_to_async(
            knowledge_storage.read_original, thread_sensitive=False
        )(document.object_key)
    except knowledge_storage.StorageError as exc:
        raise Retryable("StorageUnavailable") from exc

    try:
        task_id = await client.submit(
            filename=document.original_filename, data=data, fmt=fmt
        )
    except DoclingUnavailable as exc:
        raise Retryable("DoclingUnavailable") from exc
    except DoclingRejected:
        logger.warning("docling refused document=%s", document.id, exc_info=True)
        await fail_conversion(document.id, "ConversionFailed")
        return None

    claimed = await KnowledgeDocument.objects.filter(
        pk=document.id,
        status=KnowledgeDocument.Status.PENDING,
        conversion_task_id="",
    ).aupdate(conversion_task_id=task_id, updated_at=timezone.now())

    return task_id if claimed else None


async def poll_conversion(document_id, task_id: str) -> bool:
    """Advance one conversion. True means poll again."""

    document = await _pending(document_id)
    if document is None or document.conversion_task_id != task_id:
        return False

    if document.content:
        # An earlier run saved the text and stopped before indexing it.
        await knowledge_ingest.index_document(document)
        return False

    if timezone.now() - document.created_at > MAX_CONVERSION_AGE:
        await fail_conversion(document.id, "ConversionTimeout")
        return False

    try:
        client = build_docling_client()
        state = await client.status(task_id)
        if state in ("pending", "started"):
            await KnowledgeDocument.objects.filter(pk=document.id).aupdate(
                updated_at=timezone.now()
            )
            return True

        if state == "failure":
            await fail_conversion(document.id, "ConversionFailed")
            return False

        # The server drops a result soon after it is read: save it at once.
        markdown = (await client.result(task_id) or "").strip()
    except DoclingBusy:
        # Ask again later. No heartbeat, so endless silence is still swept.
        return True
    except DoclingUnavailable as exc:
        raise Retryable("DoclingUnavailable") from exc
    except DoclingNotConfigured:
        await fail_conversion(document.id, "DoclingNotConfigured")
        return False
    except DoclingTaskLost:
        await fail_conversion(document.id, "ConversionLost")
        return False
    except DoclingRejected:
        logger.warning("conversion failed document=%s", document.id, exc_info=True)
        await fail_conversion(document.id, "ConversionFailed")
        return False

    if not markdown:
        await fail_conversion(document.id, "NoExtractableText")
        return False

    saved = await KnowledgeDocument.objects.filter(
        pk=document.id, status=KnowledgeDocument.Status.PENDING
    ).aupdate(
        content=markdown,
        content_hash=hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
        updated_at=timezone.now(),
    )
    if saved:
        document.content = markdown
        await knowledge_ingest.index_document(document)

    return False


async def sweep_stale_conversions() -> int:
    """Fail conversions nothing is working on, including lost messages."""

    cutoff = timezone.now() - timedelta(
        seconds=settings.DOCLING_CONVERSION_TIMEOUT_SECONDS
    )
    stale = [
        pk
        async for pk in KnowledgeDocument.objects.filter(
            # Only uploads and URL imports are converted in the background.
            Q(source_url__gt="") | Q(object_key__gt="") | Q(original_filename__gt=""),
            status=KnowledgeDocument.Status.PENDING,
            updated_at__lt=cutoff,
        ).values_list("pk", flat=True)
    ]

    for pk in stale:
        await fail_conversion(pk, "ConversionTimeout")

    return len(stale)


async def fail_conversion(document_id, code: str) -> None:
    await _fail_if_pending(document_id, code)


@atomic_core
def _fail_if_pending(document_id, code: str) -> None:
    document = (
        KnowledgeDocument.objects.select_for_update()
        .filter(pk=document_id, status=KnowledgeDocument.Status.PENDING)
        .first()
    )
    if document is not None:
        knowledge_ingest.mark_failed.sync(document, code)


async def _pending(document_id) -> KnowledgeDocument | None:
    return await KnowledgeDocument.objects.filter(
        pk=document_id, status=KnowledgeDocument.Status.PENDING
    ).afirst()


async def _download(document: KnowledgeDocument) -> bool:
    """Fetch a URL import and keep it like an upload."""

    try:
        fetched = await fetch_document(document.source_url)
    except ValidationError as exc:
        await fail_conversion(document.id, _FETCH_CODES.get(type(exc), "FetchFailed"))
        return False

    if not fetched.data:
        await fail_conversion(document.id, "FetchFailed")
        return False

    await release_db_connection()

    key = await sync_to_async(knowledge_storage.store_original, thread_sensitive=False)(
        organisation_id=document.organisation_id,
        source_id=document.source_id,
        document_id=document.id,
        data=fetched.data,
        content_type=fetched.content_type,
        filename=fetched.filename,
    )
    if not key:
        raise Retryable("StorageUnavailable")

    document.object_key = key
    document.original_filename = fetched.filename[:255]
    document.content_type = fetched.content_type[:128]
    document.size_bytes = len(fetched.data)
    saved = await KnowledgeDocument.objects.filter(pk=document.id).aupdate(
        object_key=document.object_key,
        original_filename=document.original_filename,
        content_type=document.content_type,
        size_bytes=document.size_bytes,
        updated_at=timezone.now(),
    )
    if not saved:
        await sync_to_async(knowledge_storage.delete_original, thread_sensitive=False)(
            key
        )

    return bool(saved)
