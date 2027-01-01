"""The operator bridge must refuse workflow ids that belong to another organisation.

Regression: `_resolve` used `if not Model.objects.filter(...).aexists():` without
`await`. A coroutine is always truthy, so the organisation check never ran and an
authenticated user could signal another tenant's workflow (including
`approval.granted` on a high-risk action) by knowing its id.
"""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from asgiref.sync import sync_to_async
from django.test import override_settings

from apps.actions.models import ActionRequest
from apps.actions.services.policy import ensure_refund_definition, snapshot_for
from apps.common.exceptions import NotFoundError
from apps.identity.models import OrganisationMembership
from apps.interactions.services.temporal_bridge import _resolve
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "temporal-bridge-secret-key-32bytes"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)


async def _member_client(organisation, role=OrganisationMembership.Role.ADMIN):
    member = await factories.MembershipFactory.create(
        organisation=organisation, role=role
    )
    token = await aissue_hs256_token(
        subject=str(member.user_id), organisation_id=str(organisation.id), secret=SECRET
    )
    return AuthenticatedTestAsyncClient(token=token)


def _fake_temporal():
    handle = MagicMock()
    handle.signal = AsyncMock()
    return patch(
        "apps.interactions.services.temporal_bridge._handle",
        AsyncMock(return_value=handle),
    ), handle


async def _approval_request(organisation, interaction):
    definition = await sync_to_async(ensure_refund_definition)(organisation)
    return await ActionRequest.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        definition=definition,
        amount=Decimal("1000.00"),
        currency="NGN",
        correlation_id=uuid4(),
        policy_snapshot=snapshot_for(definition, Decimal("1000.00")),
    )


@pytest.mark.parametrize("prefix", ["postcall", "digital"])
async def test_interaction_workflows_are_scoped_to_the_organisation(
    db, organisation, interaction, prefix
):
    other = await factories.OrganisationFactory.create()
    workflow_id = f"{prefix}:{interaction.id}"

    assert (
        await _resolve(workflow_id=workflow_id, organisation_id=organisation.id)
        == prefix
    )

    with pytest.raises(NotFoundError):
        await _resolve(workflow_id=workflow_id, organisation_id=other.id)


async def test_approval_workflows_are_scoped_to_the_organisation(
    db, organisation, interaction
):
    other = await factories.OrganisationFactory.create()
    request = await _approval_request(organisation, interaction)
    workflow_id = f"hra:{request.id}"

    assert (
        await _resolve(workflow_id=workflow_id, organisation_id=organisation.id)
        == "hra"
    )

    with pytest.raises(NotFoundError):
        await _resolve(workflow_id=workflow_id, organisation_id=other.id)


async def test_unknown_ids_are_not_found(db, organisation):
    for workflow_id in (
        f"hra:{uuid4()}",
        f"postcall:{uuid4()}",
        "hra:not-a-uuid",
        "nonsense",
    ):
        with pytest.raises(NotFoundError):
            await _resolve(workflow_id=workflow_id, organisation_id=organisation.id)


@pytest.mark.parametrize("name", ["approval.granted", "approval.rejected"])
@override_settings(**AUTH)
async def test_members_cannot_inject_approval_signals_over_http(
    db, organisation, interaction, name
):
    """Even for their own organisation, approvals go through the /actions rules."""

    request = await _approval_request(organisation, interaction)
    client = await _member_client(organisation)
    patcher, handle = _fake_temporal()
    with patcher as connect:
        response = await client.post(
            f"/api/v1/{organisation.id}/internal/temporal/workflows/hra:{request.id}/signal/{name}",
            json={"payload": {"role": "supervisor"}},
        )

    assert response.status_code == 403
    assert "/actions/" in response.json()["detail"]
    connect.assert_not_awaited()
    handle.signal.assert_not_awaited()
    await request.arefresh_from_db()
    assert request.status == ActionRequest.Status.PENDING_APPROVAL


@override_settings(**AUTH)
async def test_non_approval_signals_still_reach_the_workflow(
    db, organisation, interaction
):
    client = await _member_client(organisation)
    patcher, handle = _fake_temporal()
    with patcher:
        response = await client.post(
            f"/api/v1/{organisation.id}/internal/temporal/workflows/digital:{interaction.id}"
            "/signal/message.received",
            json={"payload": {"text": "hello"}},
        )

    assert response.status_code == 200
    handle.signal.assert_awaited_once_with("message.received", {"text": "hello"})


@pytest.mark.parametrize(
    "path", ["/signal/message.received", "/update/note", "/cancel"]
)
@pytest.mark.parametrize("role", ["agent", "qa", "supervisor"])
@override_settings(**AUTH)
async def test_only_workflow_managers_control_a_running_workflow(
    db, organisation, interaction, path, role
):
    client = await _member_client(organisation, OrganisationMembership.Role(role))
    patcher, _ = _fake_temporal()
    with patcher as connect:
        response = await client.post(
            f"/api/v1/{organisation.id}/internal/temporal/workflows"
            f"/digital:{interaction.id}{path}",
            json={"payload": {}, "text": "x"},
        )

    assert response.status_code == 403
    connect.assert_not_awaited()
