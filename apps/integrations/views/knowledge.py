"""Approved knowledge catalog and ingest routes."""

from django.db.models import Count, Q
from ninja import Form, Router
from ninja.errors import HttpError
from ninja.files import UploadedFile
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.integrations.cache import knowledge_sources_cache
from apps.integrations.knowledge import knowledge_status
from apps.integrations.models import KnowledgeDocument, KnowledgeSource
from apps.integrations.schemas import (
    KnowledgeDocumentCreate,
    KnowledgeDocumentFromUrl,
    KnowledgeDocumentRead,
    KnowledgeFormatsResponse,
    KnowledgeSourceCreate,
    KnowledgeSourceRead,
    KnowledgeSourceUpdate,
    KnowledgeStatusRead,
)
from apps.integrations.services import knowledge_formats, knowledge_ingest

router = Router(tags=["integrations-knowledge"], auth=UniversalAuthBearer())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


def _can_list(auth) -> None:
    if (
        auth.has_permission(Permission.WORKFLOWS_PUBLISH)
        or auth.has_permission(Permission.WORKFLOWS_READ)
        or auth.has_permission(Permission.VOICE_AGENTS_READ)
    ):
        return
    auth.require(Permission.WORKFLOWS_PUBLISH)


def _source_read(
    source: KnowledgeSource, *, document_count: int = 0, indexed_count: int = 0
) -> KnowledgeSourceRead:
    return KnowledgeSourceRead(
        id=source.id,
        name=source.name,
        description=source.description,
        status=source.status,
        last_error_class=source.last_error_class,
        document_count=document_count,
        indexed_count=indexed_count,
    )


@router.get("/knowledge/status", response=KnowledgeStatusRead)
async def get_knowledge_status(request):
    _can_list(request.auth)
    return KnowledgeStatusRead(**knowledge_status())


@router.get("/knowledge/formats", response=KnowledgeFormatsResponse)
async def get_knowledge_formats(request):
    _can_list(request.auth)
    from typing import cast

    from apps.integrations.schemas import KnowledgeFormatRead

    return KnowledgeFormatsResponse(
        formats=cast(list[KnowledgeFormatRead], knowledge_formats.list_formats()),
        accept=knowledge_formats.accept_attribute(),
    )


@router.get("/knowledge/sources", response=list[KnowledgeSourceRead])
@paginate(PageEnvelope)
async def list_knowledge_sources(request):
    _can_list(request.auth)
    org_id = request.auth.organisation_id

    async def build() -> list[KnowledgeSourceRead]:
        qs = (
            KnowledgeSource.objects.filter(organisation_id=org_id)
            .annotate(
                document_count=Count("documents"),
                indexed_count=Count(
                    "documents",
                    filter=Q(documents__status=KnowledgeDocument.Status.INDEXED),
                ),
            )
            .order_by("name")
        )
        return [
            _source_read(
                source,
                document_count=source.document_count,
                indexed_count=source.indexed_count,
            )
            async for source in qs
        ]

    return await knowledge_sources_cache.aget_or_build(build, scope_id=org_id)


@router.post("/knowledge/sources", response={201: KnowledgeSourceRead})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def create_knowledge_source(request, payload: KnowledgeSourceCreate):
    try:
        source = await knowledge_ingest.create_source(
            organisation_id=request.auth.organisation_id,
            name=payload.name,
            description=payload.description,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, _source_read(source)


@router.get("/knowledge/sources/{source_id}", response=KnowledgeSourceRead)
async def get_knowledge_source(request, source_id: str):
    _can_list(request.auth)
    source = (
        await KnowledgeSource.objects.filter(
            pk=source_id, organisation_id=request.auth.organisation_id
        )
        .annotate(
            document_count=Count("documents"),
            indexed_count=Count(
                "documents",
                filter=Q(documents__status=KnowledgeDocument.Status.INDEXED),
            ),
        )
        .afirst()
    )
    if source is None:
        raise HttpError(404, "Knowledge source not found.")
    return _source_read(
        source,
        document_count=source.document_count,
        indexed_count=source.indexed_count,
    )


@router.patch("/knowledge/sources/{source_id}", response=KnowledgeSourceRead)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def patch_knowledge_source(
    request, source_id: str, payload: KnowledgeSourceUpdate
):
    try:
        source = await knowledge_ingest.update_source(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
            name=payload.name,
            description=payload.description,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    document_count = await source.documents.acount()
    indexed_count = await source.documents.filter(
        status=KnowledgeDocument.Status.INDEXED
    ).acount()
    return _source_read(
        source, document_count=document_count, indexed_count=indexed_count
    )


@router.delete("/knowledge/sources/{source_id}", response={204: None})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def delete_knowledge_source(request, source_id: str):
    try:
        await knowledge_ingest.delete_source(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return 204, None


@router.get(
    "/knowledge/sources/{source_id}/documents",
    response=list[KnowledgeDocumentRead],
)
@paginate(PageEnvelope)
async def list_knowledge_documents(request, source_id: str):
    _can_list(request.auth)
    source_exists = await KnowledgeSource.objects.filter(
        pk=source_id, organisation_id=request.auth.organisation_id
    ).aexists()
    if not source_exists:
        raise HttpError(404, "Knowledge source not found.")
    return [
        doc
        async for doc in KnowledgeDocument.objects.filter(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
        ).order_by("-created_at", "-id")
    ]


@router.post(
    "/knowledge/sources/{source_id}/documents",
    response={201: KnowledgeDocumentRead},
)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def create_knowledge_document(
    request, source_id: str, payload: KnowledgeDocumentCreate
):
    try:
        document = await knowledge_ingest.ingest_document(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
            title=payload.title,
            content=payload.content,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, document


@router.post(
    "/knowledge/sources/{source_id}/documents/upload",
    response={201: KnowledgeDocumentRead},
)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def upload_knowledge_document(
    request,
    source_id: str,
    file: UploadedFile,
    title: str = Form(""),  # type: ignore[misc] #TODO: confirm how we send extra data with files and the kind of annotations used for files
):
    data = file.read()
    try:
        document = await knowledge_ingest.ingest_uploaded_document(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
            title=title or "",
            filename=file.name or "upload",
            content_type=getattr(file, "content_type", "") or "",
            data=data,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, document


@router.post(
    "/knowledge/sources/{source_id}/documents/from-url",
    response={201: KnowledgeDocumentRead},
)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def ingest_knowledge_from_url(
    request, source_id: str, payload: KnowledgeDocumentFromUrl
):
    try:
        document = await knowledge_ingest.ingest_from_url(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
            url=payload.url,
            title=payload.title,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, document


@router.delete(
    "/knowledge/sources/{source_id}/documents/{document_id}",
    response={204: None},
)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def delete_knowledge_document(request, source_id: str, document_id: str):
    try:
        await knowledge_ingest.delete_document(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
            document_id=document_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return 204, None
