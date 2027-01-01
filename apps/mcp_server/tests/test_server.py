"""Kora's MCP server, through FastMCP's own client.

The client connects in-process; ``acting_as`` signs it in as a person. Signing
in over HTTP is covered by the connected-apps tests and ``test_web.py``.
"""

import contextlib
import json
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from django.utils import timezone
from fastmcp import Client
from fastmcp.exceptions import ToolError
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

from apps.assistant.models import AssistantSettings
from apps.assistant.tools.registry import all_tools
from apps.assistant.tools.spec import ToolKind
from apps.audit.models import AuditEvent
from apps.campaigns.models import OutboundCampaign
from apps.common.security import SecurityContext, permissions_for_role
from apps.connected_apps.models import ConnectedApp, ConnectedAppsSetting
from apps.connected_apps.services import tokens
from apps.mcp_server.auth import KoraTokenVerifier
from apps.mcp_server.catalogue import (
    AREAS,
    DRAFTS,
    offered_tools,
    what_apps_can_do,
)
from apps.mcp_server.server import build_server
from testkit import factories

pytestmark = pytest.mark.django_db


async def member_with(role, organisation=None):
    extra = {"organisation": organisation} if organisation else {}
    member = await factories.MembershipFactory.create(role=role, **extra)
    await ConnectedAppsSetting.objects.aget_or_create(
        organisation_id=member.organisation_id, defaults={"enabled": True}
    )

    return member


@contextlib.asynccontextmanager
async def acting_as(member):
    from asgiref.sync import sync_to_async

    app = await ConnectedApp.objects.acreate(
        organisation_id=member.organisation_id,
        membership=member,
        name="Claude",
        connected_at=timezone.now(),
    )

    issued = await sync_to_async(tokens._issue)(app)
    access = await KoraTokenVerifier().verify_token(issued.access_token)
    assert access is not None
    reset = auth_context_var.set(AuthenticatedUser(access))

    try:
        async with Client(build_server(None)) as client:
            yield client
    finally:
        auth_context_var.reset(reset)


async def names_for(role) -> set[str]:
    async with acting_as(await member_with(role)) as client:
        return {tool.name for tool in await client.list_tools()}


def data_of(result):
    return json.loads(result.content[0].text)["data"]


@pytest.fixture
def owner(db):
    return async_to_sync(member_with)("owner")


# --- what is offered -------------------------------------------------------------


def test_the_only_tools_that_change_anything_are_the_listed_drafts():
    writes = {spec.name for spec in offered_tools() if spec.kind == ToolKind.WRITE}
    assert writes == set(DRAFTS)

    assert writes == {
        "create_voice_agent_draft",
        "update_voice_agent_draft",
        "draft_voice_agent_prompt_change",
        "create_workflow_draft",
        "update_workflow_draft",
        "create_campaign_draft",
        "create_test_scenario_from_interaction",
    }


async def test_the_person_approving_is_only_told_what_their_role_can_read(db):
    async def can_read(role):
        member = await member_with(role)
        principal = SecurityContext(
            user_id=str(member.user_id),
            organisation_id=str(member.organisation_id),
            membership_id=str(member.pk),
            role=role,
            scopes=list(permissions_for_role(role)),
        )
        return set((await what_apps_can_do(principal))["can_read"])

    restricted = {"Approvals", "The audit log", "The security log"}
    assert restricted <= await can_read("supervisor")
    assert restricted.isdisjoint(await can_read("agent"))


def test_every_area_an_app_can_read_is_named_for_the_person_approving():
    assert {spec.domain for spec in offered_tools() if spec.name not in DRAFTS} <= set(
        AREAS
    )


async def test_each_role_sees_its_own_tools():
    owner, supervisor, agent = [
        await names_for(role) for role in ("owner", "supervisor", "agent")
    ]
    assert agent < supervisor
    assert "wallet_balance" in owner and "wallet_balance" not in supervisor
    assert "floor_snapshot" in supervisor and "floor_snapshot" not in agent
    assert "create_voice_agent_draft" in owner
    assert not agent & set(DRAFTS)


async def test_no_description_mentions_ask_koras_plans(owner):
    async with acting_as(owner) as client:
        for tool in await client.list_tools():
            text = f"{tool.description} {json.dumps(tool.input_schema)}"
            assert "$step" not in text and "plan step" not in text, tool.name


async def test_tools_say_whether_they_only_read(owner):
    async with acting_as(owner) as client:
        for tool in await client.list_tools():
            assert tool.annotations.read_only_hint is (tool.name not in DRAFTS)


# --- access ------------------------------------------------------------------------


async def test_a_hidden_tool_cannot_be_called_by_name():
    async with acting_as(await member_with("agent")) as client:
        for name in ("wallet_balance", "create_campaign_draft", "pause_campaign"):
            with pytest.raises(ToolError, match="Unknown tool"):
                await client.call_tool(name, {})


async def test_drafts_follow_the_workspaces_change_setting(owner):
    await AssistantSettings.objects.acreate(
        organisation_id=owner.organisation_id, writes_enabled=False
    )
    async with acting_as(owner) as client:
        offered = {tool.name for tool in await client.list_tools()}
        assert not offered & set(DRAFTS)

        with pytest.raises(ToolError):
            await client.call_tool("create_campaign_draft", {})


async def test_another_workspaces_records_are_not_found(owner):
    stranger = await factories.InteractionFactory.create()

    async with acting_as(owner) as client:
        with pytest.raises(ToolError, match="Not found"):
            await client.call_tool(
                "get_interaction", {"interaction_id": str(stranger.id)}
            )
        found = data_of(await client.call_tool("list_voice_agents", {}))

    assert str(stranger.organisation_id) not in json.dumps(found)


# --- results and failures ------------------------------------------------------------


async def test_contact_details_are_masked(owner):
    await factories.CustomerFactory.create(
        organisation=owner.organisation, display_name="Ada 08031234567"
    )

    async with acting_as(owner) as client:
        result = await client.call_tool("find_customer", {"query": "Ada"})

    assert "Ada" in result.content[0].text
    assert "08031234567" not in result.content[0].text


async def test_bad_input_says_what_to_fix(owner):
    async with acting_as(owner) as client:
        with pytest.raises(ToolError, match="interaction_id"):
            await client.call_tool("get_interaction", {"interaction_id": "nope"})


async def test_an_unexpected_failure_is_an_error_without_the_details(
    owner, monkeypatch
):
    spec = next(spec for spec in all_tools() if spec.name == "list_teams")

    async def broken(ctx, args):
        raise RuntimeError("secret-host refused")

    monkeypatch.setitem(spec.__dict__, "function", broken)

    async with acting_as(owner) as client:
        with pytest.raises(ToolError) as error:
            await client.call_tool("list_teams", {})

    assert "failed" in str(error.value) and "secret-host" not in str(error.value)


async def test_requests_are_limited_for_each_person(owner, settings):
    settings.MCP_RATE_LIMIT = 2
    async with acting_as(owner) as client:
        await client.call_tool("get_current_time", {})
        await client.call_tool("get_current_time", {})

        with pytest.raises(ToolError, match="Too many requests"):
            await client.call_tool("get_current_time", {})


async def test_each_call_is_audited_without_what_was_asked(owner):
    async with acting_as(owner) as client:
        await client.call_tool("get_current_time", {})

    event = await AuditEvent.objects.aget(action="connected_app.tool_used")
    assert event.metadata == {
        "app": "Claude",
        "tool": "get_current_time",
        "worked": True,
    }


# --- drafts -------------------------------------------------------------------


@pytest.fixture
def campaign_args(owner):
    centre = async_to_sync(factories.ContactCentreFactory.create)(
        organisation=owner.organisation
    )
    async_to_sync(factories.ChannelConnectionFactory.create)(
        organisation=owner.organisation,
        contact_centre=centre,
        channel="voice",
        status="active",
    )

    agent = async_to_sync(factories.VoiceAgentFactory.create)(
        organisation=owner.organisation, contact_centre=centre, status="active"
    )
    version = async_to_sync(factories.VoiceAgentVersionFactory.create)(
        voice_agent=agent, status="published", published_at=timezone.now()
    )
    agent.active_version = version
    agent.save()

    return {"name": "Renewals", "voice_agent_id": str(agent.id)}


async def test_a_retried_draft_is_made_once_and_links_to_the_console(
    owner, campaign_args, settings
):
    settings.FRONTEND_URL = "https://kora.test"

    async with acting_as(owner) as client:
        first = data_of(await client.call_tool("create_campaign_draft", campaign_args))
        again = data_of(await client.call_tool("create_campaign_draft", campaign_args))

    campaign = await OutboundCampaign.objects.aget()
    assert campaign.status == "draft"
    assert first["link"] == f"https://kora.test/app/designer/campaigns/{campaign.id}"
    assert again["campaign_id"] == first["campaign_id"]
    assert "not made again" in again["note"]


async def test_a_draft_that_cannot_be_made_says_why(owner):
    async with acting_as(owner) as client:
        with pytest.raises(ToolError):
            await client.call_tool(
                "create_campaign_draft",
                {"name": "Renewals", "voice_agent_id": str(uuid4())},
            )

    assert await OutboundCampaign.objects.acount() == 0
