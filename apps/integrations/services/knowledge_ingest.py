"""Create knowledge sources and index approved documents."""

import hashlib
import logging
from pathlib import Path

from asgiref.sync import sync_to_async

from apps.common.db import atomic_core, release_db_connection
from apps.common.exceptions import NotFoundError, ValidationError
from apps.integrations.knowledge import (
    build_embedding_client,
    build_milvus_store,
    knowledge_search_configured,
)
from apps.integrations.models import KnowledgeDocument, KnowledgeSource
from apps.integrations.services import knowledge_extract, knowledge_storage

logger = logging.getLogger(__name__)

# LangChain RecursiveCharacterTextSplitter defaults (~1000 / 200).
_CHUNK_SIZE = 1000
_CHUNK_OVERLAP = 200
_SEPARATORS = ("\n\n", "\n", ". ", " ", "")
_NOT_CONFIGURED = "KnowledgeSearchNotConfigured"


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
    return await _index_document(document)


async def ingest_uploaded_document(
    *,
    organisation_id,
    source_id,
    title: str,
    filename: str,
    content_type: str,
    data: bytes,
) -> KnowledgeDocument:
    markdown, _fmt = await sync_to_async(
        knowledge_extract.extract_markdown_from_bytes, thread_sensitive=False
    )(data=data, filename=filename, content_type=content_type)
    cleaned_title = (
        (title or "").strip() or Path(filename or "document").stem or "Document"
    )
    document = await _create_document(
        organisation_id=organisation_id,
        source_id=source_id,
        title=cleaned_title,
        content=markdown,
        original_filename=(filename or "")[:255],
        content_type=(content_type or "")[:128],
        size_bytes=len(data or b""),
    )
    if data:
        key = await sync_to_async(
            knowledge_storage.store_original, thread_sensitive=False
        )(
            organisation_id=organisation_id,
            source_id=source_id,
            document_id=document.id,
            data=data,
            content_type=content_type,
            filename=filename,
        )
        if key:
            document = await _set_object_key(document_id=document.id, object_key=key)
    return await _index_document(document)


async def ingest_from_url(
    *, organisation_id, source_id, url: str, title: str = ""
) -> KnowledgeDocument:
    markdown, inferred_name = await sync_to_async(
        knowledge_extract.extract_markdown_from_url, thread_sensitive=False
    )(url=url)
    cleaned_title = (title or "").strip() or Path(inferred_name).stem or "Document"
    return await ingest_document(
        organisation_id=organisation_id,
        source_id=source_id,
        title=cleaned_title,
        content=markdown,
        source_url=(url or "").strip()[:2048],
        original_filename=(inferred_name or "")[:255],
        content_type="text/html",
    )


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


@atomic_core
def _set_object_key(*, document_id, object_key: str) -> KnowledgeDocument:
    document = KnowledgeDocument.objects.select_for_update().get(pk=document_id)
    document.object_key = object_key
    document.save(update_fields=["object_key", "updated_at"])
    return document


async def _index_document(document: KnowledgeDocument) -> KnowledgeDocument:
    chunks = chunk_text(document.content)
    if not chunks:
        return await _mark_failed(document, "EmptyContent")

    if not knowledge_search_configured():
        return await _mark_failed(document, _NOT_CONFIGURED)

    store = build_milvus_store()
    embeder = build_embedding_client()
    if store is None or embeder is None:
        return await _mark_failed(document, _NOT_CONFIGURED)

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
        return await _mark_failed(document, type(exc).__name__)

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
def _mark_failed(document: KnowledgeDocument, error_class: str) -> KnowledgeDocument:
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
    store = build_milvus_store()
    if store is not None:
        try:
            await release_db_connection()
            await sync_to_async(store.delete_document, thread_sensitive=False)(
                organisation_id=organisation_id, document_id=str(document.id)
            )
        except Exception:  # noqa: BLE001
            logger.exception("Milvus document delete failed document=%s", document.id)
    object_key = document.object_key
    await _delete_document_row(organisation_id=organisation_id, document_id=document.id)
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
    store = build_milvus_store()
    if store is not None:
        try:
            await release_db_connection()
            await sync_to_async(store.delete_source, thread_sensitive=False)(
                organisation_id=organisation_id, source_id=str(source.id)
            )
        except Exception:  # noqa: BLE001
            logger.exception("Milvus source delete failed source=%s", source.id)
    object_keys = [
        key
        async for key in KnowledgeDocument.objects.filter(
            source_id=source.id, organisation_id=organisation_id
        )
        .exclude(object_key="")
        .values_list("object_key", flat=True)
    ]
    await _delete_source_row(organisation_id=organisation_id, source_id=source.id)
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
