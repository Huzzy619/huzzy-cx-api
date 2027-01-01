"""UniversalAuthBearer and authorization checks run natively async."""

import hashlib
import time
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.test import AsyncRequestFactory, override_settings
from django.utils import timezone
from ninja.errors import HttpError

from apps.audit.models import SecurityAuditEvent
from apps.billing.models import BillingCustomerLink
from apps.common.decorators import aenforce_authorize, authorize
from apps.common.exceptions import NotFoundError
from apps.common.security import UniversalAuthBearer
from apps.developer.models import APIKey
from apps.developer.ratelimit import RateLimitedError
from apps.identity.models import OrganisationMembership, RevokedAccessToken
from apps.identity.tokens import decode_access_token, issue_access_token
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()
    yield
    cache.clear()


async def _member(role=OrganisationMembership.Role.AGENT):
    membership = await factories.MembershipFactory.create(role=role)
    token = issue_access_token(
        subject=str(membership.user_id),
        organisation_id=str(membership.organisation_id),
        membership_id=str(membership.id),
        role=membership.role,
    )
    return membership, token


def _request(path: str = "/api/v1/auth/me", token: str | None = None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return AsyncRequestFactory().get(path, headers=headers)


async def _api_key(organisation, *, scopes=None, expires_at=None) -> str:
    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        plan_code="kora_business_monthly",
    )

    raw = f"kora_test_{organisation.id.hex[:8]}_secret"
    await APIKey.objects.acreate(
        organisation=organisation,
        name="test",
        key_prefix=raw[:16],
        key_hash=hashlib.sha256(raw.encode()).hexdigest(),
        scopes=scopes or ["interactions:read"],
        expires_at=expires_at,
    )

    return raw


def test_bearer_is_async_for_ninja():
    assert UniversalAuthBearer.is_async is True


async def test_jwt_resolves_member_context():
    membership, token = await _member()
    request = _request(token=token)

    context = await UniversalAuthBearer()(request)

    assert context.membership_id == str(membership.id)
    assert context.organisation_id == str(membership.organisation_id)
    assert request.security_context is context


async def test_revoked_jwt_is_rejected():
    _, token = await _member()
    payload = decode_access_token(token)
    await RevokedAccessToken.objects.acreate(
        jti=payload["jti"], expires_at=timezone.now() + timedelta(hours=1)
    )

    assert await UniversalAuthBearer()(_request(token=token)) is None


async def test_suspended_member_is_rejected():
    membership, token = await _member()
    membership.status = OrganisationMembership.Status.SUSPENDED
    await membership.asave(update_fields=["status"])

    assert await UniversalAuthBearer()(_request(token=token)) is None


async def test_path_organisation_mismatch_is_not_found():
    _, token = await _member()
    other = await factories.OrganisationFactory.create()

    with pytest.raises(NotFoundError):
        await UniversalAuthBearer()(
            _request(path=f"/api/v1/{other.id}/interactions", token=token)
        )


async def test_api_key_resolves_and_touches_last_used():
    organisation = await factories.OrganisationFactory.create()
    raw = await _api_key(organisation)

    context = await UniversalAuthBearer()(_request(token=raw))

    assert context.organisation_id == str(organisation.id)
    assert context.scopes == ["interactions:read"]
    key = await APIKey.objects.aget(organisation=organisation)
    assert key.last_used_at is not None


async def test_api_keys_refused_on_control_plane_routers():
    organisation = await factories.OrganisationFactory.create()
    raw = await _api_key(organisation)

    assert await UniversalAuthBearer(allow_api_keys=False)(_request(token=raw)) is None


async def test_expired_api_key_counts_a_401():
    organisation = await factories.OrganisationFactory.create()
    raw = await _api_key(organisation, expires_at=timezone.now() - timedelta(days=1))

    assert await UniversalAuthBearer()(_request(token=raw)) is None
    day = time.strftime("%Y%m%d", time.gmtime())
    assert await cache.aget(f"apikey:outcome:401:{day}") == 1


@override_settings(PUBLIC_API_RATE_LIMIT=1, PUBLIC_API_RATE_WINDOW_SECONDS=60)
async def test_api_key_rate_limit_raises_429():
    organisation = await factories.OrganisationFactory.create()
    raw = await _api_key(organisation)

    await UniversalAuthBearer()(_request(token=raw))

    with pytest.raises(RateLimitedError):
        await UniversalAuthBearer()(_request(token=raw))


async def test_async_authorize_denial_writes_audit_event():
    membership, token = await _member(role=OrganisationMembership.Role.AGENT)
    request = _request(path=f"/api/v1/{membership.organisation_id}/x", token=token)
    await UniversalAuthBearer()(request)

    with pytest.raises(HttpError) as excinfo:
        await aenforce_authorize(request, roles=[OrganisationMembership.Role.OWNER])

    assert excinfo.value.status_code == 403
    event = await SecurityAuditEvent.objects.aget(
        organisation_id=membership.organisation_id
    )
    assert "does not satisfy required roles" in event.payload["reason"]


async def test_authorize_decorator_on_async_view():
    membership, token = await _member(role=OrganisationMembership.Role.OWNER)
    request = _request(path=f"/api/v1/{membership.organisation_id}/x", token=token)
    await UniversalAuthBearer()(request)

    @authorize(roles=[OrganisationMembership.Role.OWNER])
    async def view(request):
        return "ok"

    @authorize(permissions=["platform:superpowers"])
    async def forbidden(request):
        return "never"

    assert await view(request) == "ok"

    with pytest.raises(HttpError):
        await forbidden(request)

    assert await SecurityAuditEvent.objects.filter(
        organisation_id=membership.organisation_id
    ).aexists()
