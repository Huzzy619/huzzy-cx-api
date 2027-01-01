"""Credential snapshots that let every request authenticate without the database.

They live in Django's cache (``DjangoCacheBackend``) and hold no secrets:
ids, roles, scopes and active flags. Tokens and API keys are only ever
referred to by their jti or sha256 hash.

Each snapshot keeps exactly what ``UniversalAuthBearer`` checks, so a cached
answer and a database answer always agree; ``invalidators.py`` drops a
snapshot as soon as one of those facts changes.
"""

from datetime import datetime
from typing import Any

from django.utils import timezone

from apps.common.cache_layer import BaseCacheRepository, Scope, django_backend


class RevokedTokenCache(BaseCacheRepository[bool]):
    """Is this access token's jti revoked? Asked on every request."""

    domain = "revoked"
    scope = Scope.AUTH
    backend = django_backend
    # A "not revoked" answer is rechecked after this long; a revocation is
    # written straight in (``mark_revoked``), so it applies at once.
    ttl = 60

    async def ais_revoked(self, jti: str) -> bool:
        return bool(await self.aget_or_build(lambda: _revoked_in_db(jti), jti))

    async def amark_revoked(self, jti: str, expires_at: datetime) -> None:
        remaining = int((expires_at - timezone.now()).total_seconds())
        if remaining > 0:
            # Drop any build in flight first, so a "not revoked" it read a
            # moment ago cannot be written over this.
            await self.adelete(jti)
            await self.aset(True, jti, ttl=remaining)


class MembershipSnapshotCache(BaseCacheRepository[dict]):
    """``{user_id, organisation_id, role, active, organisation_active}``."""

    domain = "membership"
    scope = Scope.AUTH
    backend = django_backend
    ttl = 300

    async def asnapshot(self, membership_id: str) -> dict | None:
        return await self.aget_or_build(
            lambda: _membership_snapshot(membership_id), membership_id
        )


class ServiceAccountSnapshotCache(BaseCacheRepository[dict]):
    """``{organisation_id, scopes}`` by client id."""

    domain = "service-account"
    scope = Scope.AUTH
    backend = django_backend
    ttl = 300

    async def asnapshot(self, client_id: str) -> dict | None:
        return await self.aget_or_build(
            lambda: _service_account_snapshot(client_id), client_id
        )


class APIKeySnapshotCache(BaseCacheRepository[dict]):
    """By key hash: id, organisation, scopes, expiry and the organisation's state."""

    domain = "api-key"
    scope = Scope.AUTH
    backend = django_backend
    ttl = 300

    async def asnapshot(self, key_hash: str) -> dict | None:
        return await self.aget_or_build(lambda: _api_key_snapshot(key_hash), key_hash)

    async def ashould_record_use(self, api_key_id: str) -> bool:
        """True at most once a minute per key, to throttle ``last_used_at`` writes."""

        return await self.aadd(1, f"used:{api_key_id}", ttl=60)


revoked_token_cache = RevokedTokenCache()
membership_snapshot_cache = MembershipSnapshotCache()
service_account_snapshot_cache = ServiceAccountSnapshotCache()
api_key_snapshot_cache = APIKeySnapshotCache()


# --- builders (the database answers) -------------------------------------------


async def _revoked_in_db(jti: str) -> bool:
    from apps.identity.models import RevokedAccessToken

    return await RevokedAccessToken.objects.filter(
        jti=jti, expires_at__gt=timezone.now()
    ).aexists()


async def _membership_snapshot(membership_id: str) -> dict[str, Any] | None:
    from apps.identity.models import OrganisationMembership

    membership = await (
        OrganisationMembership.objects.select_related("user", "organisation")
        .filter(id=membership_id)
        .afirst()
    )
    if membership is None:
        return None

    return {
        "user_id": str(membership.user_id),
        "organisation_id": str(membership.organisation_id),
        "role": membership.role,
        "active": (
            membership.status == OrganisationMembership.Status.ACTIVE
            and membership.user.is_active
        ),
        "organisation_active": membership.organisation.is_active,
    }


async def _service_account_snapshot(client_id: str) -> dict[str, Any] | None:
    from apps.developer.models import ServiceAccount

    account = await ServiceAccount.objects.filter(
        client_id=client_id, is_active=True
    ).afirst()
    if account is None:
        return None

    return {
        "organisation_id": str(account.organisation_id),
        "scopes": list(account.scopes or []),
    }


async def _api_key_snapshot(key_hash: str) -> dict[str, Any] | None:
    from apps.developer.models import APIKey

    api_key = await (
        APIKey.objects.select_related("organisation")
        .filter(key_hash=key_hash, is_active=True)
        .afirst()
    )
    if api_key is None:
        return None

    return {
        "id": str(api_key.id),
        "organisation_id": str(api_key.organisation_id),
        "scopes": list(api_key.scopes or []),
        "expires_at": api_key.expires_at,
        "organisation_active": api_key.organisation.is_active,
    }
