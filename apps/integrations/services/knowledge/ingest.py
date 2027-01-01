"""Create knowledge sources and index approved documents."""

import hashlib
import logging
from pathlib import PurePosixPath
from urllib.parse import urlparse

from asgiref.sync import sync_to_async
from django.db import transaction

from apps.common.db import atomic_core, release_db_connection
from apps.common.exceptions import (
    NotFoundError,
    ServiceUnavailableError,
    ValidationError,
)
from apps.integrations.knowledge import (
    build_embedding_client,
    knowledge_search_configured,
)
from apps.integrations.models import KnowledgeDocument, KnowledgeSource
from apps.integrations.services.knowledge import storage as knowledge_storage
from apps.integrations.services.knowledge.fetch import check_url
from apps.integrations.services.knowledge.formats import (
    MAX_UPLOAD_BYTES,
    resolve_format,
)
from apps.integrations.vector_store import build_vector_store

logger = logging.getLogger(__name__)

# LangChain RecursiveCharacterTextSplitter defaults (~1000 / 200).
_CHUNK_SIZE = 1000
_CHUNK_OVERLAP = 200
_SEPARATORS = ("\n\n", "\n", ". ", " ", "")
_NOT_CONFIGURED = "KnowledgeSearchNotConfigured"
_MAX_URL_LENGTH = 2048


def chunk_text(
    content: str, *, size: int = _CHUNK_SIZE, overlap: int = _CHUNK_OVERLAP
) -> list[str]:
    """Recursive character splitter aligned with LangChain defaults."""

    text = (content or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []
    if len(text) <= size:
        return [text]

    chunks: list[str] = []
    start = 0
    n = len(text)
    while start < n:
        end = min(start + size, n)
        if end < n:
            window = text[start:end]
            break_at = -1
            for sep in _SEPARATORS:
                if not sep:
                    continue

                idx = window.rfind(sep)
                if idx >= int(size * 0.3):
                    break_at = idx + len(sep)
                    break

            if break_at > 0:
                end = start + break_at

        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= n:
            break

        start = max(end - overlap, start + 1)

    return chunks


def _refresh_source_status(source: KnowledgeSource) -> KnowledgeSource:
    docs = source.documents.all()
    if not docs.exists():
        source.status = KnowledgeSource.Status.EMPTY
        source.last_error_class = ""
    elif (
        docs.filter(status=KnowledgeDocument.Status.FAILED).exists()
        and not docs.filter(status=KnowledgeDocument.Status.INDEXED).exists()
    ):
        source.status = KnowledgeSource.Status.ERROR
        source.last_error_class = (
            docs.filter(status=KnowledgeDocument.Status.FAILED)
            .values_list("last_error_class", flat=True)
            .first()
            or "IngestFailed"
        )
    elif docs.filter(status=KnowledgeDocument.Status.INDEXED).exists():
        source.status = KnowledgeSource.Status.READY
        source.last_error_class = ""
    else:
        source.status = KnowledgeSource.Status.EMPTY
        source.last_error_class = ""

    source.save(update_fields=["status", "last_error_class", "updated_at"])
    return source


async def create_source(
    *, organisation_id, name: str, description: str = ""
) -> KnowledgeSource:
    cleaned = (name or "").strip()
    if not cleaned:
        raise ValidationError("Name is required.")

    if await KnowledgeSource.objects.filter(
        organisation_id=organisation_id, name__iexact=cleaned
    ).aexists():
        raise ValidationError("A knowledge source with this name already exists.")

    return await KnowledgeSource.objects.acreate(
        organisation_id=organisation_id,
        name=cleaned,
        description=(description or "").strip(),
        status=KnowledgeSource.Status.EMPTY,
    )


@atomic_core
def update_source(
    *,
    organisation_id,
    source_id,
    name: str | None = None,
    description: str | None = None,
) -> KnowledgeSource:
    source = _locked_source(organisation_id, source_id)
    fields = ["updated_at"]

    if name is not None:
        cleaned = name.strip()
        if not cleaned:
            raise ValidationError("Name is required.")

        clash = (
            KnowledgeSource.objects.filter(
                organisation_id=organisation_id, name__iexact=cleaned
            )
            .exclude(pk=source.pk)
            .exists()
        )
        if clash:
            raise ValidationError("A knowledge source with this name already exists.")

        source.name = cleaned
        fields.append("name")

    if description is not None:
        source.description = description.strip()
        fields.append("description")

    source.save(update_fields=fields)
    return source


async def ingest_document(
    *,
    organisation_id,
    source_id,
    title: str,
    content: str,
    original_filename: str = "",
    content_type: str = "",
    size_bytes: int = 0,
    object_key: str = "",
    source_url: str = "",
) -> KnowledgeDocument:
    document = await _create_document(
        organisation_id=organisation_id,
        source_id=source_id,
        title=title,
        content=content,
        original_filename=original_filename,
        content_type=content_type,
        size_bytes=size_bytes,
        object_key=object_key,
        source_url=source_url,
    )
    return await index_document(document)


async def ingest_uploaded_document(
    *,
    organisation_id,
    source_id,
    title: str,
    filename: str,
    content_type: str,
    data: bytes,
) -> KnowledgeDocument:
    """Check and keep the file, then convert it in the background."""

    if not data:
        raise ValidationError("Uploaded file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValidationError("File exceeds the 10 MB upload limit.")

    try:
        resolve_format(filename=filename, content_type=content_type)
    except LookupError as exc:
        raise ValidationError(
            "Unsupported file type. Use a format listed under Knowledge formats."
        ) from exc

    document = await _create_pending_document(
        organisation_id=organisation_id,
        source_id=source_id,
        title=(title or "").strip()
        or PurePosixPath(filename or "document").stem
        or "Document",
        original_filename=(filename or "upload")[:255],
        content_type=(content_type or "")[:128],
        size_bytes=len(data),
    )

    await release_db_connection()

    key = await sync_to_async(knowledge_storage.store_original, thread_sensitive=False)(
        organisation_id=organisation_id,
        source_id=source_id,
        document_id=document.id,
        data=data,
        content_type=content_type,
        filename=filename,
    )

    if not key:
        # The converter reads the stored file, so there is nothing to keep.
        await _delete_document_row(
            organisation_id=organisation_id, document_id=document.id
        )
        raise ServiceUnavailableError(
            "Document storage is unavailable. Try again shortly."
        )

    return await _attach_original(document_id=document.id, object_key=key)


async def ingest_from_url(
    *, organisation_id, source_id, url: str, title: str = ""
) -> KnowledgeDocument:
    """Record the import. The download and conversion happen in the background."""

    cleaned_url = (url or "").strip()
    if not cleaned_url:
        raise ValidationError("URL is required.")
    if len(cleaned_url) > _MAX_URL_LENGTH:
        raise ValidationError("URL is too long.")

    await check_url(cleaned_url)
    stem = PurePosixPath(urlparse(cleaned_url).path).stem

    return await _create_pending_document(
        organisation_id=organisation_id,
        source_id=source_id,
        title=(title or "").strip() or stem or "Document",
        source_url=cleaned_url,
        enqueue=True,
    )


def _enqueue_conversion(document_id: str) -> None:
    from workers.knowledge_tasks import convert_knowledge_document

    try:
        convert_knowledge_document.delay(document_id)
    except Exception:  # noqa: BLE001 - the row is saved; the sweeper reports it
        logger.exception("knowledge conversion not enqueued document=%s", document_id)


@atomic_core
def _create_pending_document(
    *,
    organisation_id,
    source_id,
    title: str,
    original_filename: str = "",
    content_type: str = "",
    size_bytes: int = 0,
    source_url: str = "",
    enqueue: bool = False,
) -> KnowledgeDocument:
    source = _locked_source(organisation_id, source_id)
    document = KnowledgeDocument.objects.create(
        organisation_id=organisation_id,
        source=source,
        title=title[:255],
        content="",
        status=KnowledgeDocument.Status.PENDING,
        original_filename=original_filename,
        content_type=content_type,
        size_bytes=size_bytes,
        source_url=source_url,
    )

    if enqueue:
        transaction.on_commit(lambda: _enqueue_conversion(str(document.id)))

    return document


@atomic_core
def _attach_original(*, document_id, object_key: str) -> KnowledgeDocument:
    document = KnowledgeDocument.objects.select_for_update().get(pk=document_id)
    document.object_key = object_key
    document.save(update_fields=["object_key", "updated_at"])
    transaction.on_commit(lambda: _enqueue_conversion(str(document.id)))

    return document


@atomic_core
def _create_document(
    *,
    organisation_id,
    source_id,
    title: str,
    content: str,
    original_filename: str = "",
    content_type: str = "",
    size_bytes: int = 0,
    object_key: str = "",
    source_url: str = "",
) -> KnowledgeDocument:
    """Save a new document, with a hash of its content to notice later changes."""

    source = _locked_source(organisation_id, source_id)
    cleaned_title = (title or "").strip()
    cleaned_content = (content or "").strip()

    if not cleaned_title:
        raise ValidationError("Title is required.")
    if not cleaned_content:
        raise ValidationError("Content is required.")

    return KnowledgeDocument.objects.create(
        organisation_id=organisation_id,
        source=source,
        title=cleaned_title,
        content=cleaned_content,
        content_hash=hashlib.sha256(cleaned_content.encode("utf-8")).hexdigest(),
        status=KnowledgeDocument.Status.PENDING,
        original_filename=original_filename or "",
        content_type=content_type or "",
        size_bytes=max(int(size_bytes or 0), 0),
        object_key=object_key or "",
        source_url=source_url or "",
    )


async def index_document(document: KnowledgeDocument) -> KnowledgeDocument:
    """Embed and store the text, and record the outcome on the document.

    The document can be deleted while this runs, which happens in a background
    task. Any vectors written for it are then removed.
    """

    try:
        return await _index(document)
    except KnowledgeDocument.DoesNotExist:
        store = build_vector_store()
        if store is not None:
            await release_db_connection()
            await sync_to_async(store.delete_document, thread_sensitive=False)(
                organisation_id=document.organisation_id,
                document_id=str(document.id),
            )

        return document


async def _index(document: KnowledgeDocument) -> KnowledgeDocument:
    chunks = chunk_text(document.content)
    if not chunks:
        return await mark_failed(document, "EmptyContent")

    if not knowledge_search_configured():
        return await mark_failed(document, _NOT_CONFIGURED)

    store = build_vector_store()
    embeder = build_embedding_client()
    if store is None or embeder is None:
        return await mark_failed(document, _NOT_CONFIGURED)

    try:
        vectors = await embeder.embed_many(chunks)
        rows = []
        for index, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True)):
            rows.append(
                {
                    "id": f"{document.id}:{index}",
                    "organisation_id": str(document.organisation_id),
                    "source_id": str(document.source_id),
                    "document_id": str(document.id),
                    "title": document.title[:512],
                    "snippet": chunk[:4000],
                    "embedding": vector,
                }
            )

        await release_db_connection()
        await sync_to_async(store.upsert_chunks, thread_sensitive=False)(rows)
    except Exception as exc:  # noqa: BLE001
        logger.exception("knowledge ingest failed document=%s", document.id)
        return await mark_failed(document, type(exc).__name__)

    return await _mark_indexed(document, chunk_count=len(chunks))


@atomic_core
def _mark_indexed(
    document: KnowledgeDocument, *, chunk_count: int
) -> KnowledgeDocument:
    locked = (
        KnowledgeDocument.objects.select_for_update()
        .select_related("source")
        .get(pk=document.pk)
    )

    locked.status = KnowledgeDocument.Status.INDEXED
    locked.chunk_count = chunk_count
    locked.last_error_class = ""
    locked.save(
        update_fields=["status", "chunk_count", "last_error_class", "updated_at"]
    )
    _refresh_source_status(locked.source)

    return locked


@atomic_core
def mark_failed(document: KnowledgeDocument, error_class: str) -> KnowledgeDocument:
    locked = (
        KnowledgeDocument.objects.select_for_update()
        .select_related("source")
        .get(pk=document.pk)
    )

    locked.status = KnowledgeDocument.Status.FAILED
    locked.chunk_count = 0
    locked.last_error_class = error_class[:80]
    locked.save(
        update_fields=["status", "chunk_count", "last_error_class", "updated_at"]
    )
    _refresh_source_status(locked.source)

    return locked


async def retry_document(
    *, organisation_id, source_id, document_id
) -> KnowledgeDocument:
    """Read a failed document again, without the person uploading it again."""

    document = await _reopen_failed(organisation_id, source_id, document_id)
    if document.content:
        return await index_document(document)

    return document


@atomic_core
def _reopen_failed(organisation_id, source_id, document_id) -> KnowledgeDocument:
    source = _locked_source(organisation_id, source_id)
    document = (
        KnowledgeDocument.objects.select_for_update()
        .filter(pk=document_id, source=source)
        .first()
    )
    if document is None:
        raise NotFoundError("Knowledge document not found.")
    if document.status != KnowledgeDocument.Status.FAILED:
        raise ValidationError("Only a document that failed can be tried again.")

    document.status = KnowledgeDocument.Status.PENDING
    document.last_error_class = ""
    document.conversion_task_id = ""
    document.save(
        update_fields=["status", "last_error_class", "conversion_task_id", "updated_at"]
    )
    _refresh_source_status(source)

    if not document.content:
        transaction.on_commit(lambda: _enqueue_conversion(str(document.id)))

    return document


async def delete_document(*, organisation_id, source_id, document_id) -> None:
    document = (
        await KnowledgeDocument.objects.select_related("source")
        .filter(
            pk=document_id,
            source_id=source_id,
            organisation_id=organisation_id,
        )
        .afirst()
    )
    if document is None:
        raise NotFoundError("Knowledge document not found.")

    object_key = document.object_key
    document_id = str(document.id)
    await _delete_document_row(organisation_id=organisation_id, document_id=document.id)
    store = build_vector_store()
    if store is not None:
        try:
            await release_db_connection()
            await sync_to_async(store.delete_document, thread_sensitive=False)(
                organisation_id=organisation_id, document_id=document_id
            )
        except Exception:  # noqa: BLE001
            logger.exception("Vector document delete failed document=%s", document_id)

    if object_key:
        await release_db_connection()
        await sync_to_async(knowledge_storage.delete_original, thread_sensitive=False)(
            object_key
        )


@atomic_core
def _delete_document_row(*, organisation_id, document_id) -> None:
    document = (
        KnowledgeDocument.objects.select_for_update()
        .select_related("source")
        .filter(pk=document_id, organisation_id=organisation_id)
        .first()
    )
    if document is None:
        raise NotFoundError("Knowledge document not found.")

    source = document.source
    document.delete()
    _refresh_source_status(source)


async def delete_source(*, organisation_id, source_id) -> None:
    source = await KnowledgeSource.objects.filter(
        pk=source_id, organisation_id=organisation_id
    ).afirst()
    if source is None:
        raise NotFoundError("Knowledge source not found.")

    object_keys = [
        key
        async for key in KnowledgeDocument.objects.filter(
            source_id=source.id, organisation_id=organisation_id
        )
        .exclude(object_key="")
        .values_list("object_key", flat=True)
    ]

    source_pk = str(source.id)
    await _delete_source_row(organisation_id=organisation_id, source_id=source.id)
    store = build_vector_store()
    if store is not None:
        try:
            await release_db_connection()
            await sync_to_async(store.delete_source, thread_sensitive=False)(
                organisation_id=organisation_id, source_id=source_pk
            )
        except Exception:  # noqa: BLE001
            logger.exception("Vector source delete failed source=%s", source_pk)

    for key in object_keys:
        await release_db_connection()
        await sync_to_async(knowledge_storage.delete_original, thread_sensitive=False)(
            key
        )


@atomic_core
def _delete_source_row(*, organisation_id, source_id) -> None:
    source = (
        KnowledgeSource.objects.select_for_update()
        .filter(pk=source_id, organisation_id=organisation_id)
        .first()
    )
    if source is None:
        raise NotFoundError("Knowledge source not found.")

    source.documents.all().delete()
    source.delete()


def _locked_source(organisation_id, source_id) -> KnowledgeSource:
    source = (
        KnowledgeSource.objects.select_for_update()
        .filter(pk=source_id, organisation_id=organisation_id)
        .first()
    )
    if source is None:
        raise NotFoundError("Knowledge source not found.")

    return source
