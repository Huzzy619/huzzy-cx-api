"""Developer API key management.

Mounted at ``/{organisation_id}/developers``. Only signed-in members with
``developer:keys:manage`` may manage keys; API-key principals never can.
"""

import logging
from uuid import UUID

from ninja import Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.billing.services.entitlements import require_plan_entitlement
from apps.common.exceptions import KoraError, NotFoundError, PermissionDeniedError
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import SecurityContext, UniversalAuthBearer
from apps.developer.models import APIKey
from apps.developer.schemas import (
    APIKeyCreated,
    APIKeyCreateInput,
    APIKeyRead,
    ScopeRead,
)
from apps.developer.scopes import scopes_as_dicts, validate_scopes

logger = logging.getLogger(__name__)

router = Router(tags=["developers"], auth=UniversalAuthBearer())


async def _require_key_manager(auth: SecurityContext) -> None:
    if auth.role == "api_consumer":
        raise PermissionDeniedError("API keys cannot manage API keys.")
    auth.require(Permission.DEVELOPER_KEYS_MANAGE)
    await require_plan_entitlement(
        organisation_id=auth.organisation_id,
        entitlement="developer_api",
    )


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


@router.get("/api-scopes", response=list[ScopeRead])
async def list_scopes(request):
    await _require_key_manager(request.auth)
    return scopes_as_dicts()


@router.get("/api-keys", response=list[APIKeyRead])
@paginate(PageEnvelope)
async def list_keys(request):
    await _require_key_manager(request.auth)
    return [
        key
        async for key in APIKey.objects.filter(
            organisation_id=request.auth.organisation_id
        )
    ]


@router.post("/api-keys", response={201: APIKeyCreated})
async def create_key(request, payload: APIKeyCreateInput):
    await _require_key_manager(request.auth)
    try:
        scopes = validate_scopes(payload.scopes)
    except KoraError as exc:
        raise _http(exc) from exc
    from apps.organisations.models import Organisation

    organisation = await Organisation.objects.aget(pk=request.auth.organisation_id)
    instance, secret = await APIKey.agenerate(
        organisation,
        payload.name.strip(),
        scopes,
        expires_at=payload.expires_at,
        environment=payload.environment,
        created_by_id=request.auth.user_id,
    )
    logger.info(
        "api_key.created key_id=%s organisation_id=%s environment=%s",
        instance.id,
        organisation.id,
        instance.environment,
    )
    body = APIKeyRead.from_orm(instance).dict()
    return 201, {**body, "secret": secret}


@router.delete("/api-keys/{key_id}", response=APIKeyRead)
async def revoke_key(request, key_id: UUID):
    await _require_key_manager(request.auth)
    key = await APIKey.objects.filter(
        pk=key_id, organisation_id=request.auth.organisation_id
    ).afirst()
    if key is None:
        raise NotFoundError("API key not found.")
    if key.is_active:
        await key.arevoke()
        logger.info(
            "api_key.revoked key_id=%s organisation_id=%s",
            key.id,
            key.organisation_id,
        )
    return key
