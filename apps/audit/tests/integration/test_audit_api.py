"""Audit trail list endpoints."""

import pytest

from apps.audit.models import AuditEvent, SecurityAuditEvent, arecord_audit_event
from apps.audit.repositories import security_audit_event_repository
from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = pytest.mark.integration


async def _member(organisation, role) -> AuthenticatedTestAsyncClient:
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    client = AuthenticatedTestAsyncClient()

    async def call(method: str, path: str, **params):
        return await client.request(
            method,
            f"/api/v1/{organisation.id}/audit{path}",
            user_id=user.pk,
            organisation_id=organisation.id,
            role=role,
            membership_id=membership.pk,
            **params,
        )

    call.user = user

    return call


@pytest.mark.django_db
async def test_owner_reads_security_and_operational_audit(organisation):
    owner_call = await _member(organisation, OrganisationMembership.Role.OWNER)
    await security_audit_event_repository.acreate(
        organisation_id=organisation.id,
        actor_id=str(owner_call.user.id),
        action=SecurityAuditEvent.Action.USER_INVITED,
        resource_type="membership",
        resource_id="mem-1",
        payload={"email": "new@example.com"},
    )

    await arecord_audit_event(
        organisation=organisation,
        actor_type=AuditEvent.ActorType.USER,
        actor_id=str(owner_call.user.id),
        action="campaign.created",
        resource_type="campaign",
        resource_id="camp-1",
        metadata={"name": "Collections"},
    )

    security = await owner_call("GET", "/security")
    assert security.status_code == 200, security.content
    body = security.json()
    assert body["count"] == 1
    assert body["items"][0]["action"] == SecurityAuditEvent.Action.USER_INVITED
    assert body["items"][0]["action_label"] == "New User Invited"
    assert body["items"][0]["actor_label"] == owner_call.user.full_name

    events = await owner_call("GET", "/events")
    assert events.status_code == 200, events.content
    assert events.json()["count"] == 1
    assert events.json()["items"][0]["action"] == "campaign.created"

    agent = await _member(organisation, OrganisationMembership.Role.AGENT)
    assert (await agent("GET", "/security")).status_code == 403
    assert (await agent("GET", "/security")).status_code == 403
    assert (await agent("GET", "/security")).status_code == 403
