"""Settings > Connected apps: the switch, the list and Disconnect."""

import pytest
from asgiref.sync import async_to_sync
from django.utils import timezone

from apps.connected_apps.models import ConnectedApp
from apps.connected_apps.tests.conftest import as_member
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = pytest.mark.django_db


def path(member, rest=""):
    return f"/{member.organisation_id}/connected-apps{rest}"


async def connect(member, name="Claude"):
    return await ConnectedApp.objects.acreate(
        organisation_id=member.organisation_id,
        membership=member,
        name=name,
        connected_at=timezone.now(),
    )


@pytest.fixture
def colleague(member):
    return async_to_sync(factories.MembershipFactory.create)(
        organisation=member.organisation, role="agent"
    )


async def test_owner_sees_everyones_apps_and_others_only_their_own(member, colleague):
    await connect(member, "Claude")
    await connect(colleague, "Cursor")
    client = AuthenticatedTestAsyncClient()
    everyone = (await client.get(path(member), **as_member(member))).json()
    own = (await client.get(path(member), **as_member(colleague))).json()
    assert {app["name"] for app in everyone["apps"]} == {"Claude", "Cursor"}
    assert [app["name"] for app in own["apps"]] == ["Cursor"]
    assert (everyone["can_manage"], own["can_manage"]) == (True, False)
    assert everyone["server_url"] == "https://mcp.test/mcp"


async def test_unfinished_and_disconnected_apps_are_not_listed(member):
    await ConnectedApp.objects.acreate(
        organisation_id=member.organisation_id, membership=member
    )
    gone = await connect(member)
    await ConnectedApp.objects.filter(pk=gone.pk).aupdate(revoked_at=timezone.now())
    client = AuthenticatedTestAsyncClient()
    assert (await client.get(path(member), **as_member(member))).json()["apps"] == []


async def test_only_owners_and_admins_change_the_switch(member, colleague):
    client = AuthenticatedTestAsyncClient()
    refused = await client.patch(
        path(member), json={"enabled": False}, **as_member(colleague)
    )
    changed = await client.patch(
        path(member), json={"enabled": False}, **as_member(member)
    )
    assert refused.status_code == 403
    assert changed.json()["enabled"] is False


async def test_disconnect_rules(member, colleague):
    mine = await connect(member)
    theirs = await connect(colleague)
    client = AuthenticatedTestAsyncClient()
    refused = await client.delete(path(member, f"/{mine.id}"), **as_member(colleague))
    allowed = await client.delete(path(member, f"/{theirs.id}"), **as_member(member))
    assert (refused.status_code, allowed.status_code) == (404, 204)
    await theirs.arefresh_from_db()
    assert theirs.revoked_at is not None


async def test_another_workspaces_app_is_not_found(member):
    stranger = await factories.MembershipFactory.create(role="owner")
    app = await connect(stranger)
    client = AuthenticatedTestAsyncClient()
    response = await client.delete(path(member, f"/{app.id}"), **as_member(member))
    assert response.status_code == 404
