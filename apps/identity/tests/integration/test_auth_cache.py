"""Authentication answers from cached snapshots, and changes apply at once."""

import hashlib
from datetime import timedelta

import pytest
from asgiref.sync import async_to_sync
from django.db import connection
from django.test import AsyncRequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.billing.models import BillingCustomerLink
from apps.common.security import UniversalAuthBearer
from apps.developer.models import APIKey
from apps.identity.models import OrganisationMembership
from apps.identity.repositories import revoked_access_token_repository
from apps.identity.tokens import decode_access_token, issue_access_token
from apps.organisations.models import Organisation
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db, pytest.mark.security]


async def _member(role=OrganisationMembership.Role.AGENT):
    membership = await factories.MembershipFactory.create(role=role)
    token = issue_access_token(
        subject=str(membership.user_id),
        organisation_id=str(membership.organisation_id),
        membership_id=str(membership.id),
        role=membership.role,
    )
    return membership, token


def _request(token: str):
    return AsyncRequestFactory().get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
    )


async def _authenticate(token: str):
    return await UniversalAuthBearer()(_request(token))


def test_warm_jwt_authentication_needs_no_queries():
    # Sync test: query capture must run outside the event loop; the async ORM
    # work still runs on this thread (thread-sensitive), so it is counted.
    _, token = async_to_sync(_member)()
    async_to_sync(_authenticate)(token)  # warms the snapshot and revocation answer

    with CaptureQueriesContext(connection) as queries:
        context = async_to_sync(_authenticate)(token)

    assert context is not None
    assert len(queries) == 0


async def test_revocation_applies_to_the_very_next_request():
    _, token = await _member()
    assert await _authenticate(token) is not None
    payload = decode_access_token(token)
    await revoked_access_token_repository.aremember(
        jti=payload["jti"], expires_at=timezone.now() + timedelta(minutes=10)
    )
    assert await _authenticate(token) is None


async def test_role_change_applies_at_once():
    membership, token = await _member(role=OrganisationMembership.Role.AGENT)
    assert (await _authenticate(token)).role == "agent"
    membership.role = OrganisationMembership.Role.ADMIN
    await membership.asave(update_fields=["role"])
    assert (await _authenticate(token)).role == "admin"


async def test_suspended_membership_is_rejected_at_once():
    membership, token = await _member()
    await _authenticate(token)
    membership.status = OrganisationMembership.Status.SUSPENDED
    await membership.asave(update_fields=["status"])
    assert await _authenticate(token) is None


async def test_deactivated_user_is_rejected_at_once():
    membership, token = await _member()
    await _authenticate(token)
    user = await membership.__class__.objects.select_related("user").aget(
        pk=membership.pk
    )
    user.user.is_active = False
    await user.user.asave(update_fields=["is_active"])
    assert await _authenticate(token) is None


async def test_suspended_organisation_is_rejected_at_once():
    membership, token = await _member()
    await _authenticate(token)
    organisation = await Organisation.objects.aget(pk=membership.organisation_id)
    organisation.status = Organisation.Status.SUSPENDED
    await organisation.asave(update_fields=["status"])
    assert await _authenticate(token) is None


async def _api_key(organisation) -> tuple[str, APIKey]:
    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        plan_code="kora_business_monthly",
    )

    raw = f"kora_test_{organisation.id.hex[:8]}_cache"
    api_key = await APIKey.objects.acreate(
        organisation=organisation,
        name="test",
        key_prefix=raw[:16],
        key_hash=hashlib.sha256(raw.encode()).hexdigest(),
        scopes=["interactions:read"],
    )

    return raw, api_key


async def test_api_key_use_is_recorded_at_most_once_a_minute():
    organisation = await factories.OrganisationFactory.create()
    raw, api_key = await _api_key(organisation)

    await _authenticate(raw)
    await api_key.arefresh_from_db()
    first_use = api_key.last_used_at
    assert first_use is not None

    await _authenticate(raw)
    await api_key.arefresh_from_db()
    assert api_key.last_used_at == first_use


async def test_deactivated_api_key_is_rejected_at_once():
    organisation = await factories.OrganisationFactory.create()
    raw, api_key = await _api_key(organisation)
    assert await _authenticate(raw) is not None
    api_key.is_active = False
    await api_key.asave(update_fields=["is_active"])
    assert await _authenticate(raw) is None


async def test_plan_change_applies_to_entitlement_checks_at_once():
    from apps.billing.services.plans.entitlements import plan_code_for_organisation

    organisation = await factories.OrganisationFactory.create()
    await _api_key(organisation)
    code = await plan_code_for_organisation(organisation_id=organisation.id)
    assert code == "kora_business_monthly"
    link = await BillingCustomerLink.objects.aget(organisation=organisation)
    link.plan_code = "kora_starter_monthly"
    await link.asave(update_fields=["plan_code"])
    code = await plan_code_for_organisation(organisation_id=organisation.id)
    assert code == "kora_starter_monthly"


async def test_revocation_wins_over_a_check_in_flight():
    from apps.identity.cache import revoked_token_cache

    _, token = await _member()
    jti = decode_access_token(token)["jti"]

    async def stale_answer() -> bool:
        # Logout lands while this request is still reading "not revoked".
        await revoked_access_token_repository.aremember(
            jti=jti, expires_at=timezone.now() + timedelta(minutes=10)
        )
        return False

    await revoked_token_cache.aget_or_build(stale_answer, jti)
    assert await _authenticate(token) is None
