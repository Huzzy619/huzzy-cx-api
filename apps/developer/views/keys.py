"""Developer API key management.

Mounted at ``/{organisation_id}/developers``. Only signed-in members with
``developer:keys:manage`` may manage keys; API-key principals never can.
"""

from uuid import UUID

from ninja import Router
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.security import UniversalAuthBearer
from apps.developer.schemas import (
    APIKeyCreated,
    APIKeyCreateInput,
    APIKeyRead,
    ScopeRead,
)
from apps.developer.scopes import scopes_as_dicts, validate_scopes
from apps.developer.services.keys import (
    CreateAPIKeyService,
    ListAPIKeysService,
    RevokeAPIKeyService,
)
from apps.developer.utils import require_key_manager

router = Router(tags=["developers"], auth=UniversalAuthBearer())


@router.get("/api-scopes", response=list[ScopeRead])
async def list_scopes(request):
    """The permissions an API key can be given.

    Used by: web Developer > API keys (/app/developer/api-keys), Create key.
    """

    await require_key_manager(request.auth)
    return scopes_as_dicts()


@router.get("/api-keys", response=list[APIKeyRead])
@paginate(PageEnvelope)
async def list_keys(request):
    """The organisation's API keys. The keys themselves are never shown again.

    Used by: web Developer > API keys and Settings.
    """

    await require_key_manager(request.auth)
    return await ListAPIKeysService(
        organisation_id=request.auth.organisation_id
    ).process()


@router.post("/api-keys", response={201: APIKeyCreated})
async def create_key(request, payload: APIKeyCreateInput):
    """Create an API key. This is the only time the full key is returned.

    Used by: web Developer > API keys.
    """

    await require_key_manager(request.auth)

    try:
        scopes = validate_scopes(payload.scopes)
    except KoraError as exc:
        raise kora_http(exc) from exc

    created = await CreateAPIKeyService(
        organisation_id=request.auth.organisation_id,
        user_id=request.auth.user_id,
        name=payload.name,
        scopes=scopes,
        expires_at=payload.expires_at,
        environment=payload.environment,
    ).process()

    return 201, created


@router.delete("/api-keys/{key_id}", response=APIKeyRead)
async def revoke_key(request, key_id: UUID):
    """Revoke an API key, so it stops working.

    Used by: web Developer > API keys.
    """

    await require_key_manager(request.auth)
    return await RevokeAPIKeyService(
        organisation_id=request.auth.organisation_id, key_id=key_id
    ).process()
