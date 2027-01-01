"""S30 (STUDIO-50): fleet metrics filtered to one agent and split by version."""

from datetime import timedelta
from urllib.parse import urlencode

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.interactions.models import Interaction, InteractionAssignment
from apps.voice_agents.models import VoiceToolInvocation
from testkit import factories

from .test_s27_analytics import AUTH, _client

pytestmark = pytest.mark.integration


async def _conversation(org, centre, conn, queue, version, *, status, escalate=False):
    when = timezone.now() - timedelta(hours=1)
    row = await factories.InteractionFactory.create(
        organisation=org,
        contact_centre=centre,
        channel_connection=conn,
        queue=queue,
        status=status,
        started_at=when,
        answered_at=when,
        ended_at=when + timedelta(seconds=60),
    )

    session = await factories.VoiceSessionFactory.create(
        organisation=org,
        interaction=row,
        voice_agent_version=version,
        room_name=f"r-{row.id}",
        decision_trace=[{"handoff_reason": "customer asked for a person"}]
        if escalate
        else [],
    )

    if escalate:
        agent = await factories.AgentProfileFactory.create(organisation=org)
        await InteractionAssignment.objects.acreate(
            interaction=row,
            agent=agent,
            queue=queue,
            status=InteractionAssignment.Status.ENDED,
        )

    return row, session


@override_settings(**AUTH)
async def test_agent_performance_is_filtered_and_split_by_version(
    db, organisation, contact_centre, channel_connection
):
    queue = await factories.QueueFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    mine = await factories.VoiceAgentFactory.create(
        organisation=organisation, contact_centre=contact_centre, name="Mine"
    )
    other = await factories.VoiceAgentFactory.create(
        organisation=organisation, contact_centre=contact_centre, name="Other"
    )
    v1 = await factories.VoiceAgentVersionFactory.create(voice_agent=mine, version=1)
    v2 = await factories.VoiceAgentVersionFactory.create(voice_agent=mine, version=2)
    ov = await factories.VoiceAgentVersionFactory.create(voice_agent=other, version=1)
    args = (organisation, contact_centre, channel_connection, queue)
    _, s1 = await _conversation(*args, v1, status=Interaction.Status.COMPLETED)
    await _conversation(*args, v2, status=Interaction.Status.COMPLETED)
    escalated, _ = await _conversation(
        *args, v2, status=Interaction.Status.COMPLETED, escalate=True
    )
    await _conversation(*args, ov, status=Interaction.Status.COMPLETED)

    for i, status in enumerate(["succeeded", "failed"]):
        await VoiceToolInvocation.objects.acreate(
            organisation=organisation,
            voice_session=s1,
            tool_name="get_support_case",
            idempotency_key=f"k{i}",
            status=status,
        )

    client = await _client(organisation)
    now = timezone.now()
    q = urlencode(
        {"from": (now - timedelta(days=1)).isoformat(), "to": now.isoformat()}
    )
    body = (
        await client.get(f"/api/v1/{organisation.id}/analytics/agents/{mine.id}?{q}")
    ).json()
    assert body["summary"]["conversations"] == 3
    assert body["summary"]["escalated_rate"] == 33.3
    assert [(v["version"], v["conversations"]) for v in body["versions"]] == [
        (2, 2),
        (1, 1),
    ]
    reason = body["escalation_reasons"][0]
    assert reason["key"] == "asked_for_person"
    assert reason["interaction_ids"] == [str(escalated.id)]
    assert body["tools"] == [
        {"tool": "get_support_case", "calls": 2, "failed": 1, "error_rate": 50.0}
    ]
    assert body["cost_per_conversation"] is None

    fleet = (await client.get(f"/api/v1/{organisation.id}/analytics/agents?{q}")).json()
    row = next(i for i in fleet["items"] if i["agent_id"] == str(mine.id))
    assert row["conversations"] == body["summary"]["conversations"]
    assert row["escalated_rate"] == body["summary"]["escalated_rate"]

    filtered = (
        await client.get(
            f"/api/v1/{organisation.id}/analytics/summary?{q}&voice_agent_id={other.id}"
        )
    ).json()

    assert filtered["current"]["conversations"] == 1

    missing = await client.get(
        f"/api/v1/{organisation.id}/analytics/agents/00000000-0000-0000-0000-000000000000?{q}"
    )
    assert missing.status_code == 404
