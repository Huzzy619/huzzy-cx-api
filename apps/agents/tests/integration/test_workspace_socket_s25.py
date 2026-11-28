"""S25: the workspace socket serves console personas, scoped by group (RT-01/03)."""

import pytest
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.test import override_settings

from apps.agents.consumers_workspace import WorkspaceConsumer
from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "workspace-socket-s25-test-secret"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET, AUTH_TOKEN_SECRET=SECRET, AUTH_JWT_ALGORITHM="HS256"
)


async def _token(organisation, role):
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    return await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )


@pytest.mark.django_db(transaction=True)
@override_settings(**AUTH)
async def test_owner_connects_and_gets_org_frames_but_not_agent_frames(
    db, organisation
):
    token = await _token(organisation, OrganisationMembership.Role.OWNER)
    owner = WebsocketCommunicator(
        WorkspaceConsumer.as_asgi(), f"/ws/v1/workspace?token={token}"
    )
    connected, _ = await owner.connect(timeout=15)
    assert connected is True
    await owner.receive_json_from()  # presence hello

    layer = get_channel_layer()
    await layer.group_send(
        f"org.{organisation.id}.workspace",
        {
            "type": "workspace.frame",
            "frame": "interaction.updated",
            "payload": {"interaction_id": "x"},
        },
    )
    frame = await owner.receive_json_from()
    assert frame == {"type": "interaction.updated", "payload": {"interaction_id": "x"}}

    agent = await factories.AgentProfileFactory.create(organisation=organisation)
    await layer.group_send(
        f"agent.{agent.id}.workspace",
        {"type": "workspace.frame", "frame": "offer.created", "payload": {}},
    )
    assert await owner.receive_nothing(timeout=0.2)
    await owner.disconnect()


@pytest.mark.django_db(transaction=True)
@override_settings(**AUTH)
async def test_admin_connects(db, organisation):
    token = await _token(organisation, OrganisationMembership.Role.ADMIN)
    admin = WebsocketCommunicator(
        WorkspaceConsumer.as_asgi(), f"/ws/v1/workspace?token={token}"
    )
    connected, _ = await admin.connect(timeout=15)
    assert connected is True
    await admin.disconnect()


@pytest.mark.django_db(transaction=True)
@override_settings(**AUTH)
async def test_saving_an_interaction_publishes_interaction_updated(
    db, organisation, contact_centre, channel_connection
):
    token = await _token(organisation, OrganisationMembership.Role.OWNER)
    owner = WebsocketCommunicator(
        WorkspaceConsumer.as_asgi(), f"/ws/v1/workspace?token={token}"
    )
    assert (await owner.connect(timeout=15))[0] is True
    await owner.receive_json_from()

    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
    )
    frame = await owner.receive_json_from(timeout=5)
    assert frame["type"] == "interaction.updated"
    assert frame["payload"]["interaction_id"] == str(interaction.id)
    assert set(frame["payload"]) <= {
        "interaction_id",
        "status",
    }  # ids only, no PII (RT-03)
    await owner.disconnect()
