"""Requesting one call with an API key, with details about the customer."""

import pytest

from apps.campaigns.models import CallbackRequest
from apps.developer.models import APIKey
from testkit import factories

pytestmark = pytest.mark.integration


@pytest.fixture
def channel(db, owner):
    return factories.ChannelConnectionFactory(organisation=owner.organisation)


async def _post(client, owner, channel, **fields):
    _, secret = await APIKey.agenerate(
        owner.organisation, "Calls", ["callbacks:create"]
    )
    return await client.post(
        f"/api/v1/{owner.organisation.id}/campaigns/callbacks",
        json={
            "phone_number": "+2348012345678",
            "channel_connection_id": str(channel.id),
            **fields,
        },
        headers={"Authorization": f"Bearer {secret}"},
    )


async def test_details_are_kept_for_the_call_but_not_returned(client, owner, channel):
    response = await _post(client, owner, channel, variables={"first_name": "Ada"})
    assert response.status_code == 201, response.content
    assert "variables" not in response.json()
    callback = await CallbackRequest.objects.aget(pk=response.json()["id"])
    assert callback.variables == {"first_name": "Ada"}


@pytest.mark.parametrize(
    "variables",
    [
        {"note": "x" * 201},
        {f"field_{number}": "x" for number in range(31)},
        {"first name": "Ada"},
        {"amount": {"nested": "value"}},
    ],
)
async def test_details_beyond_the_limits_are_refused(client, owner, channel, variables):
    response = await _post(client, owner, channel, variables=variables)
    assert response.status_code == 422
    assert not await CallbackRequest.objects.aexists()


async def test_an_unpublished_agent_is_a_plain_error(client, owner, channel):
    agent = await factories.VoiceAgentFactory.create(
        organisation=owner.organisation, status="draft"
    )
    response = await _post(client, owner, channel, voice_agent_id=str(agent.id))
    assert response.status_code == 400
    assert "active and published" in response.content.decode()
