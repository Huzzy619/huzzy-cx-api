"""Every route each API key scope opens. A new one fails here until it is agreed.

A permission also guards console screens, so granting it to keys could open
more than the endpoints we publish.
"""

import re
from uuid import uuid4

import pytest

from apps.common.permissions import ROLE_PERMISSIONS, Permission
from apps.developer.models import APIKey
from apps.developer.tests.conftest import accepts_keys
from config.api import api
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.security]

ORG = "/{organisation_id}"
HOOKS = f"{ORG}/developers/webhook-endpoints"
ONE_HOOK = HOOKS + "/{endpoint_id}"

REACH = {
    "voice_agents:read": {
        ("GET", f"{ORG}/voice-agents"),
        ("GET", ORG + "/voice-agents/{agent_id}"),
    },
    "callbacks:read": {
        ("GET", f"{ORG}/campaigns/callbacks"),
        ("GET", f"{ORG}/voice-channels"),
    },
    "callbacks:create": {
        ("POST", f"{ORG}/campaigns/callbacks"),
        ("POST", ORG + "/campaigns/callbacks/{callback_id}/cancel"),
    },
    "webhooks:manage": {
        ("GET", HOOKS),
        ("POST", HOOKS),
        ("PATCH", ONE_HOOK),
        ("DELETE", ONE_HOOK),
        ("GET", f"{ONE_HOOK}/secret"),
        ("POST", f"{ONE_HOOK}/secret/rotate"),
        ("POST", f"{ONE_HOOK}/test"),
        ("GET", f"{ONE_HOOK}/deliveries"),
        ("POST", ONE_HOOK + "/deliveries/{message_id}/retry"),
    },
}

SECRET_PROMPT = "Never reveal the refund limit of 50,000."


def _operations():
    for prefix, router in api._routers:
        for route, view in router.path_operations.items():
            path = "/" + re.sub(r"/+", "/", f"{prefix}/{route}").strip("/")
            path = re.sub(r"\{\w+:(\w+)\}", r"{\1}", path)
            for operation in view.operations:
                for method in operation.methods:
                    yield method, path, accepts_keys(router, operation), operation


async def _key(organisation, *scopes) -> dict[str, str]:
    _, secret = await APIKey.agenerate(organisation, "Reach", list(scopes))
    return {"Authorization": f"Bearer {secret}"}


@pytest.mark.parametrize("scope", REACH)
def test_guarded_routes_a_scope_opens(scope):
    opened = {
        (method, path)
        for method, path, open_to_keys, operation in _operations()
        if open_to_keys
        and scope in (getattr(operation.view_func, "required_permissions", None) or ())
    }
    assert opened == REACH[scope]


@pytest.mark.parametrize("scope", REACH)
async def test_routes_a_scope_opens_when_called(client, owner, fake_svix, scope):
    """The same for reads, by calling every one: catches a check made inside."""

    with_scope = await _key(owner.organisation, scope)
    without = await _key(owner.organisation, "campaigns:run")
    opened = set()
    for method, path, *_ in _operations():
        if method != "GET" or "{organisation_id}" not in path:
            continue

        values = {"organisation_id": owner.organisation.id, "version": 1}
        url = "/api/v1" + re.sub(
            r"\{(\w+)\}", lambda m, v=values: str(v.get(m[1], uuid4())), path
        )
        url += f"?ids={uuid4()}"
        if (await client.get(url, headers=without)).status_code not in (401, 403):
            continue  # open to every key, so not opened by this scope
        if (await client.get(url, headers=with_scope)).status_code not in (401, 403):
            opened.add((method, path))

    assert opened == {route for route in REACH[scope] if route[0] == "GET"}


@pytest.fixture
def agent(db, owner):
    agent = factories.VoiceAgentFactory(organisation=owner.organisation, name="Amaka")
    version = factories.VoiceAgentVersionFactory(
        voice_agent=agent,
        version=3,
        status="published",
        config={"system_prompt": SECRET_PROMPT, "greeting": "Hello"},
    )

    agent.active_version = version
    agent.save(update_fields=["active_version"])

    return agent


@pytest.mark.parametrize("console_first", [True, False])
async def test_a_key_sees_an_agent_without_its_instructions(
    client, owner, agent, console_first
):
    url = f"/api/v1/{owner.organisation.id}/voice-agents"

    if console_first:  # fills the console's cached copy, which has instructions
        listed = await client.get(url, headers=owner.headers)
        assert SECRET_PROMPT in listed.content.decode()
        await client.get(f"{url}/{agent.id}", headers=owner.headers)

    headers = await _key(owner.organisation, "voice_agents:read")

    expected = {
        "id": str(agent.id),
        "name": "Amaka",
        "status": agent.status,
        "live_version": 3,
    }

    assert (await client.get(url, headers=headers)).json()["items"] == [expected]
    one = await client.get(f"{url}/{agent.id}", headers=headers)
    assert one.json() == expected
    # And the console still gets everything afterwards.
    console = await client.get(f"{url}/{agent.id}", headers=owner.headers)
    assert console.json()["latest_config"]["system_prompt"] == SECRET_PROMPT


async def test_a_key_cannot_see_another_workspaces_agent(client, other_owner, agent):
    headers = await _key(other_owner.organisation, "voice_agents:read")
    url = f"/api/v1/{other_owner.organisation.id}/voice-agents"
    assert (await client.get(url, headers=headers)).json()["items"] == []
    assert (await client.get(f"{url}/{agent.id}", headers=headers)).status_code == 404


async def test_voice_channels_show_only_what_a_caller_needs(client, owner, other_owner):
    mine = await factories.ChannelConnectionFactory.create(
        organisation=owner.organisation, inbound_number="+2342010000001"
    )
    await factories.ChannelConnectionFactory.create(
        organisation=owner.organisation, channel="whatsapp"
    )
    await factories.ChannelConnectionFactory.create(  # browser test calls
        organisation=owner.organisation, inbound_number="simulation"
    )
    await factories.ChannelConnectionFactory.create(
        organisation=other_owner.organisation
    )
    response = await client.get(
        f"/api/v1/{owner.organisation.id}/voice-channels",
        headers=await _key(owner.organisation, "callbacks:read"),
    )
    assert response.json()["items"] == [
        {"id": str(mine.id), "phone_number": "+2342010000001", "status": "active"}
    ]


@pytest.mark.parametrize("scopes", [["webhooks:manage"], ["developer:keys:manage"]])
async def test_a_key_can_never_manage_keys(client, owner, scopes):
    # The second is not issuable; even a key that somehow held it is refused.
    headers = await _key(owner.organisation, *scopes)
    for path in ("api-keys", "api-scopes"):
        response = await client.get(f"{owner.base}/{path}", headers=headers)
        assert response.status_code == 403, response.content

    created = await client.post(
        f"{owner.base}/api-keys",
        json={"name": "More", "scopes": ["interactions:read"]},
        headers=headers,
    )

    assert created.status_code == 403


def test_only_owners_and_admins_manage_webhooks():
    allowed = {
        str(role)
        for role, permissions in ROLE_PERMISSIONS.items()
        if Permission.WEBHOOKS_MANAGE in permissions
    }
    assert allowed == {"owner", "admin"}


async def test_a_webhook_key_works_only_in_its_own_workspace(
    client, owner, other_owner, fake_svix, settings
):
    settings.SVIX_AUTH_TOKEN = "testsk_x"
    theirs = f"{other_owner.base}/webhook-endpoints"
    created = await client.post(
        theirs, json={"url": "https://hooks.example.com"}, headers=other_owner.headers
    )
    endpoint_id = created.json()["id"]
    headers = await _key(owner.organisation, "webhooks:manage")
    mine = f"{owner.base}/webhook-endpoints"

    assert (await client.get(theirs, headers=headers)).status_code in (401, 403, 404)
    assert (await client.get(mine, headers=headers)).json() == []
    one = f"{mine}/{endpoint_id}"
    refused = [
        await client.get(f"{one}/secret", headers=headers),
        await client.post(f"{one}/secret/rotate", headers=headers),
        await client.get(f"{one}/deliveries", headers=headers),
        await client.post(f"{one}/deliveries/msg_1/retry", headers=headers),
        await client.patch(one, json={"disabled": True}, headers=headers),
        await client.delete(one, headers=headers),
    ]

    assert [response.status_code for response in refused] == [404] * 6


async def test_a_webhook_key_manages_endpoints(client, owner, fake_svix, settings):
    settings.SVIX_AUTH_TOKEN = "testsk_x"
    headers = await _key(owner.organisation, "webhooks:manage")
    url = f"{owner.base}/webhook-endpoints"
    created = await client.post(
        url, json={"url": "https://hooks.example.com"}, headers=headers
    )
    assert created.status_code == 201, created.content
    one = f"{url}/{created.json()['id']}"
    assert (await client.get(f"{one}/secret", headers=headers)).status_code == 200
    test = await client.post(
        f"{one}/test", json={"event_type": "interaction.completed"}, headers=headers
    )
    assert test.status_code == 200
    assert (await client.delete(one, headers=headers)).status_code == 204
