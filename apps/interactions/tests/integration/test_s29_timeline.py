"""S29: one ordered timeline per conversation (INS-30/32), with secrets redacted."""

from datetime import timedelta

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.integrations.models import ToolInvocation
from apps.interactions.models import InteractionAssignment, InteractionEvent
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "s29-timeline-test-secret-32b"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET, AUTH_TOKEN_SECRET=SECRET, AUTH_JWT_ALGORITHM="HS256"
)


@override_settings(**AUTH)
async def test_timeline_orders_lifecycle_ai_tools_and_people(
    db, organisation, contact_centre, channel_connection
):
    start = timezone.now() - timedelta(minutes=10)
    queue = await factories.QueueFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        queue=queue,
        started_at=start,
        answered_at=start + timedelta(seconds=2),
        ended_at=start + timedelta(minutes=6),
    )

    await factories.VoiceSessionFactory.create(
        organisation=organisation,
        interaction=interaction,
        room_name="s29-room",
        decision_trace=[
            {"event": "intent", "summary": "Card dispute"},
            {"handoff_reason": "refund_over_ai_limit"},
        ],
        started_at=start + timedelta(seconds=2),
    )

    tool = await ToolInvocation.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        tool_name="lookup_card",
        status=ToolInvocation.Status.SUCCESS,
        idempotency_key="s29-tool",
        result_summary={"status": "blocked", "access_token": "do-not-leak"},
    )

    await ToolInvocation.objects.filter(pk=tool.pk).aupdate(
        created_at=start + timedelta(seconds=30)
    )
    agent = await factories.AgentProfileFactory.create(organisation=organisation)
    assignment = await InteractionAssignment.objects.acreate(
        interaction=interaction,
        agent=agent,
        queue=queue,
        status=InteractionAssignment.Status.ENDED,
        assigned_at=start + timedelta(seconds=70),
        ended_at=start + timedelta(minutes=6),
    )

    await InteractionAssignment.objects.filter(pk=assignment.pk).aupdate(
        created_at=start + timedelta(seconds=65)
    )

    await InteractionEvent.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        source=InteractionEvent.Source.AGENT,
        source_scope="transfer",
        source_event_id="s29-transfer",
        event_type="transfer.requested",
        occurred_at=start + timedelta(minutes=5),
        payload={"mode": "warm", "handover_note": "Refund ₦45k"},
    )

    owner = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=owner, role="owner"
    )
    token = await aissue_hs256_token(
        subject=str(owner.pk), organisation_id=str(organisation.id), secret=SECRET
    )
    response = await AuthenticatedTestAsyncClient(token=token).get(
        f"/api/v1/{organisation.id}/interactions/{interaction.id}/timeline"
    )
    assert response.status_code == 200, response.content
    items = response.json()["items"]
    kinds = [item["kind"] for item in items]
    assert kinds[0] == "started"

    assert (
        kinds.index("tool")
        < kinds.index("offered")
        < kinds.index("accepted")
        < kinds.index("event")
        < kinds.index("ended")
    )

    assert [item["text"] for item in items if item["kind"] == "ai"] == [
        "Card dispute",
        "refund over ai limit",
    ]
    tool_item = next(item for item in items if item["kind"] == "tool")
    assert tool_item["text"] == "lookup_card"
    assert tool_item["provenance"] == "verified"
    assert "access_token" not in tool_item["payload"]["result"]
    offsets = [item["at_ms"] for item in items if item["at_ms"] is not None]
    assert offsets == sorted(offsets)
    transfer = next(item for item in items if item["kind"] == "event")
    assert transfer["payload"]["handover_note"] == "Refund ₦45k"


def _route_check(route, at=None, scope=0.1):
    step = {
        "node": "route",
        "route": route,
        "source": "jev",
        "signals": {"route": 0.9, "query_is_beyond_agent_scope": scope},
    }

    if at is not None:
        step["at"] = at.isoformat()

    return step


async def _timeline(organisation, interaction):
    owner = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=owner, role="owner"
    )
    token = await aissue_hs256_token(
        subject=str(owner.pk), organisation_id=str(organisation.id), secret=SECRET
    )
    response = await AuthenticatedTestAsyncClient(token=token).get(
        f"/api/v1/{organisation.id}/interactions/{interaction.id}/timeline"
    )
    assert response.status_code == 200, response.content

    return response.json()["items"]


@override_settings(**AUTH)
async def test_handover_checks_are_named_timed_and_grouped(
    db, organisation, contact_centre, channel_connection
):
    from apps.voice_agents.models import VoiceToolInvocation

    start = timezone.now() - timedelta(minutes=5)
    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        started_at=start,
        ended_at=start + timedelta(minutes=3),
    )

    session = await factories.VoiceSessionFactory.create(
        organisation=organisation,
        interaction=interaction,
        room_name="s29-checks",
        started_at=start,
        decision_trace=[
            _route_check("continue", start + timedelta(seconds=10)),
            _route_check("continue", start + timedelta(seconds=20), scope=0.6),
            _route_check("continue", start + timedelta(seconds=40)),
            _route_check("handoff", start + timedelta(seconds=50)),
            _route_check("handoff", start + timedelta(seconds=60))
            | {"outcome": "OVERFLOW"},
            _route_check("handoff", start + timedelta(seconds=70))
            | {"outcome": "AGENT_RESERVED"},
        ],
    )

    verify = await VoiceToolInvocation.objects.acreate(
        organisation=organisation,
        voice_session=session,
        interaction=interaction,
        tool_name="verify_caller_identity",
        idempotency_key="s29-verify",
        status="succeeded",
        result={"status": "verified"},
    )

    await VoiceToolInvocation.objects.filter(pk=verify.pk).aupdate(
        created_at=start + timedelta(seconds=30)
    )

    items = await _timeline(organisation, interaction)
    texts = [(item["kind"], item["text"]) for item in items]

    assert texts == [
        ("started", "Conversation started"),
        ("ai", "Handover checks: stayed with the AI agent (2)"),
        ("tool", "verify_caller_identity"),
        ("ai", "Handover check: stayed with the AI agent"),
        ("ai", "Handover check: chose a person"),
        ("ai", "Handover check: chose a person, but no one was free"),
        ("ai", "Handover check: handed over to a person"),
        ("ended", "Conversation ended"),
    ]

    grouped = items[1]
    assert grouped["at_ms"] == 10_000
    assert [check["at"] for check in grouped["payload"]["checks"]] == [
        (start + timedelta(seconds=10)).isoformat(),
        (start + timedelta(seconds=20)).isoformat(),
    ]
    assert items[2]["payload"]["result"] == {"status": "verified"}


@override_settings(**AUTH)
async def test_an_agent_tool_call_is_not_listed_twice(
    db, organisation, contact_centre, channel_connection
):
    from apps.interactions.services.reading.access import ListInteractionToolsService
    from apps.voice_agents.models import VoiceToolInvocation

    start = timezone.now() - timedelta(minutes=5)
    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        started_at=start,
    )

    session = await factories.VoiceSessionFactory.create(
        organisation=organisation, interaction=interaction, room_name="s29-dupes"
    )
    await VoiceToolInvocation.objects.acreate(
        organisation=organisation,
        voice_session=session,
        interaction=interaction,
        tool_name="getAccountSummary",
        idempotency_key="s29-voice-summary",
        status="succeeded",
        result={"result": {"balance": 10}},
    )

    # The HTTP call the agent's tool made, recorded by the integration layer.
    await ToolInvocation.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        tool_name="getAccountSummary",
        status=ToolInvocation.Status.SUCCESS,
        idempotency_key="s29-http-summary",
        result_summary={"balance": 10},
    )

    # A desk agent's own lookup has no agent tool call behind it and stays.
    await ToolInvocation.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        tool_name="lookupOrder",
        status=ToolInvocation.Status.SUCCESS,
        idempotency_key="s29-desk-lookup",
        result_summary={"order": "A1"},
    )

    tools = await ListInteractionToolsService(organisation.id, interaction.id).process()
    assert sorted(tool["tool_name"] for tool in tools) == [
        "getAccountSummary",
        "lookupOrder",
    ]
    items = await _timeline(organisation, interaction)
    assert sorted(item["text"] for item in items if item["kind"] == "tool") == [
        "getAccountSummary",
        "lookupOrder",
    ]
