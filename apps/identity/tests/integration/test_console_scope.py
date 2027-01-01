"""Organisation path, page envelope, account updates, and the public LiveKit URL."""

from decimal import Decimal
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from django.test import override_settings

from apps.actions.models import ActionRequest
from apps.actions.services.policy import ensure_refund_definition
from apps.identity.models import OrganisationMembership
from apps.integrations.models import IntegrationSource
from apps.interactions.models import InteractionAssignment
from apps.routing.services.desk import accept_offer
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "console-scope-secret-32bytes-min"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    LIVEKIT_PUBLIC_URL="ws://127.0.0.1:7880",
)
PASSWORD = "Str0ng-pass"


async def _client(user, organisation) -> AuthenticatedTestAsyncClient:
    token = await aissue_hs256_token(
        subject=str(user.pk),
        organisation_id=str(organisation.id),
        secret=SECRET,
    )
    return AuthenticatedTestAsyncClient(token=token)


@override_settings(**AUTH)
async def test_profile_organisation_and_password(db):
    organisation = await factories.OrganisationFactory.create(name="Before")
    user = await factories.UserFactory.create(
        password=PASSWORD, full_name="Before Name"
    )
    await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.OWNER,
    )

    client = await _client(user, organisation)

    updated = await client.patch(
        "/api/v1/auth/me",
        json={"full_name": "Ada Owner", "phone_number": "+2348000000000"},
    )
    assert updated.status_code == 200, updated.content
    assert updated.json()["full_name"] == "Ada Owner"
    assert updated.json()["phone_number"] == "+2348000000000"

    organisation_body = await client.patch(
        f"/api/v1/{organisation.id}/organisations/me",
        json={
            "name": "After",
            "country_code": "ng",
            "default_timezone": "Africa/Lagos",
        },
    )

    assert organisation_body.status_code == 200, organisation_body.content
    assert organisation_body.json()["name"] == "After"
    assert organisation_body.json()["country_code"] == "NG"

    changed = await client.post(
        "/api/v1/auth/password",
        json={"current_password": PASSWORD, "new_password": "N3w-pass!"},
    )
    assert changed.status_code == 200, changed.content
    assert changed.json()["access_token"]
    await user.arefresh_from_db()
    assert await user.acheck_password("N3w-pass!")


@pytest.fixture
def console_owner(db):
    organisation = factories.OrganisationFactory()
    user = factories.UserFactory()
    factories.MembershipFactory(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.OWNER,
    )

    interaction = factories.InteractionFactory(organisation=organisation)
    ActionRequest.objects.create(
        organisation=organisation,
        interaction=interaction,
        definition=ensure_refund_definition(organisation),
        amount=Decimal("10.00"),
        currency="NGN",
        initiator_user=user,
        correlation_id=uuid4(),
    )

    IntegrationSource.objects.create(
        organisation=organisation,
        name="Ledger",
        source_type=IntegrationSource.SourceType.OPENAPI,
    )

    return user, organisation


@override_settings(**AUTH)
async def test_lists_use_the_page_envelope_and_a_foreign_path_is_hidden(
    console_owner,
):
    user, organisation = console_owner
    client = await _client(user, organisation)

    actions = await client.get(f"/api/v1/{organisation.id}/actions")
    assert actions.status_code == 200, actions.content
    body = actions.json()
    assert body["count"] == 1
    assert body["page"] == 1
    assert body["page_size"] == 20
    assert body["items"][0]["code"] == "refund"

    empty = await client.get(f"/api/v1/{organisation.id}/workspace/offers")
    assert empty.status_code == 200
    assert empty.json()["items"] == []
    assert empty.json()["count"] == 0
    assert empty.json()["page"] == 1

    sources = await client.get(f"/api/v1/{organisation.id}/integrations/sources")
    assert sources.status_code == 200
    assert sources.json()["items"][0]["name"] == "Ledger"

    quality = await client.get(f"/api/v1/{organisation.id}/interactions/quality")
    assert quality.status_code == 200
    assert quality.json()["items"] == []

    other = await factories.OrganisationFactory.create()
    hidden = await client.get(f"/api/v1/{other.id}/actions")
    assert hidden.status_code == 404


@override_settings(
    **AUTH,
    LIVEKIT_URL="ws://livekit.invalid",
    LIVEKIT_API_KEY="devkey",
    LIVEKIT_API_SECRET="secret_dev_key_koracx_32chars_min",
)
async def test_accept_returns_the_public_media_url(db):
    organisation = await factories.OrganisationFactory.create()
    user = await factories.UserFactory.create()
    agent = await factories.AgentProfileFactory.create(
        organisation=organisation, user=user
    )
    interaction = await factories.InteractionFactory.create(organisation=organisation)
    await factories.VoiceSessionFactory.create(
        organisation=organisation,
        interaction=interaction,
        room_name="desk-room",
    )

    assignment = await InteractionAssignment.objects.acreate(
        interaction=interaction,
        agent=agent,
        status=InteractionAssignment.Status.OFFERED,
    )

    with (
        patch("apps.routing.services.desk.mint_room_token", return_value="room-token"),
        patch(
            "apps.routing.services.desk.drop_ai_from_live_room",
            new_callable=AsyncMock,
            return_value=[],
        ),
    ):
        result = await accept_offer(assignment_id=assignment.id, agent=agent)

    assert result["token"] == "room-token"
    assert result["media_url"] == "ws://127.0.0.1:7880"
