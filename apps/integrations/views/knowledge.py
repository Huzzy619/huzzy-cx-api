"""Approved knowledge catalog and ingest routes."""

from uuid import UUID

from ninja import Form, Router
from ninja.files import UploadedFile
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.integrations.knowledge import knowledge_status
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
from apps.integrations.services.knowledge import formats as knowledge_formats
from apps.integrations.services.knowledge import ingest as knowledge_ingest
from apps.integrations.services.knowledge.catalog import (
    GetKnowledgeSourceService,
    ListKnowledgeDocumentsService,
    ListKnowledgeSourcesService,
    UpdateKnowledgeSourceService,
)
from apps.integrations.utils import can_list_knowledge, knowledge_source_read

# Knowledge is managed in the console, so API keys are refused.
router = Router(
    tags=["integrations-knowledge"], auth=UniversalAuthBearer(allow_api_keys=False)
)


@router.get("/knowledge/status", response=KnowledgeStatusRead)
async def get_knowledge_status(request):
    """Whether knowledge search is ready to use on this deployment.

    Used by: web Settings > Integrations > Knowledge and Agent Studio.
    """

    can_list_knowledge(request.auth)
    return KnowledgeStatusRead(**knowledge_status())


@router.get("/knowledge/formats", response=KnowledgeFormatsResponse)
async def get_knowledge_formats(request):
    """The file types that can be uploaded.

    Used by: web Settings > Integrations > Knowledge.
    """

    can_list_knowledge(request.auth)

    from typing import cast

    from apps.integrations.schemas import KnowledgeFormatRead

    return KnowledgeFormatsResponse(
        formats=cast(list[KnowledgeFormatRead], knowledge_formats.list_formats()),
        accept=knowledge_formats.accept_attribute(),
    )


@router.get("/knowledge/sources", response=list[KnowledgeSourceRead])
@paginate(PageEnvelope)
async def list_knowledge_sources(request):
    """The organisation's knowledge collections.

    Used by: web Settings > Integrations > Knowledge and Agent Studio.
    """

    can_list_knowledge(request.auth)
    return await ListKnowledgeSourcesService(
        organisation_id=request.auth.organisation_id
    ).process()


@router.post("/knowledge/sources", response={201: KnowledgeSourceRead})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def create_knowledge_source(request, payload: KnowledgeSourceCreate):
    """Create a knowledge collection.

    Used by: web Settings > Integrations > Knowledge.
    """

    try:
        source = await knowledge_ingest.create_source(
            organisation_id=request.auth.organisation_id,
            name=payload.name,
            description=payload.description,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, knowledge_source_read(source)


@router.get("/knowledge/sources/{source_id}", response=KnowledgeSourceRead)
async def get_knowledge_source(request, source_id: UUID):
    """One knowledge collection.

    Used by: no app calls it yet; the console reads the list.
    """

    can_list_knowledge(request.auth)
    return await GetKnowledgeSourceService(
        organisation_id=request.auth.organisation_id, source_id=source_id
    ).process()


@router.patch("/knowledge/sources/{source_id}", response=KnowledgeSourceRead)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def patch_knowledge_source(
    request, source_id: UUID, payload: KnowledgeSourceUpdate
):
    """Rename or describe a knowledge collection.

    Used by: no app screen yet.
    """

    try:
        return await UpdateKnowledgeSourceService(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
            name=payload.name,
            description=payload.description,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.delete("/knowledge/sources/{source_id}", response={204: None})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def delete_knowledge_source(request, source_id: UUID):
    """Delete a knowledge collection and its documents.

    Used by: web Settings > Integrations > Knowledge.
    """

    try:
        await knowledge_ingest.delete_source(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 204, None


@router.get(
    "/knowledge/sources/{source_id}/documents",
    response=list[KnowledgeDocumentRead],
)
@paginate(PageEnvelope)
async def list_knowledge_documents(request, source_id: UUID):
    """The documents in a collection, and whether each is ready.

    Used by: web Settings > Integrations > Knowledge.
    """

    can_list_knowledge(request.auth)
    return await ListKnowledgeDocumentsService(
        organisation_id=request.auth.organisation_id, source_id=source_id
    ).process()


@router.post(
    "/knowledge/sources/{source_id}/documents",
    response={201: KnowledgeDocumentRead},
)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def create_knowledge_document(
    request, source_id: UUID, payload: KnowledgeDocumentCreate
):
    """Add a document from typed text.

    Used by: web Settings > Integrations > Knowledge.
    """

    try:
        document = await knowledge_ingest.ingest_document(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
            title=payload.title,
            content=payload.content,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, document


@router.post(
    "/knowledge/sources/{source_id}/documents/upload",
    response={201: KnowledgeDocumentRead},
)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def upload_knowledge_document(
    request,
    source_id: UUID,
    file: UploadedFile,
    title: str = Form(""),  # type: ignore[misc] #TODO: confirm how we send extra data with files and the kind of annotations used for files
):
    """Add a document from a file.

    Used by: web Settings > Integrations > Knowledge.
    """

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
        raise kora_http(exc) from exc

    return 201, document


@router.post(
    "/knowledge/sources/{source_id}/documents/from-url",
    response={201: KnowledgeDocumentRead},
)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def ingest_knowledge_from_url(
    request, source_id: UUID, payload: KnowledgeDocumentFromUrl
):
    """Add a document from a web page.

    Used by: web Settings > Integrations > Knowledge, Add from URL.
    """

    try:
        document = await knowledge_ingest.ingest_from_url(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
            url=payload.url,
            title=payload.title,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, document


@router.post(
    "/knowledge/sources/{source_id}/documents/{document_id}/retry",
    response=KnowledgeDocumentRead,
)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def retry_knowledge_document(request, source_id: UUID, document_id: UUID):
    """Process a document again after it failed.

    Used by: web Settings > Integrations > Knowledge.
    """

    try:
        return await knowledge_ingest.retry_document(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
            document_id=document_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.delete(
    "/knowledge/sources/{source_id}/documents/{document_id}",
    response={204: None},
)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def delete_knowledge_document(request, source_id: UUID, document_id: UUID):
    """Delete a document, so agents stop using it.

    Used by: web Settings > Integrations > Knowledge.
    """

    try:
        await knowledge_ingest.delete_document(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
            document_id=document_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 204, None
