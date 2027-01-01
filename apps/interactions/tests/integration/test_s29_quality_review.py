"""S29 quality review workflow (INS-40): visibility, notes, acknowledge/dispute."""

from datetime import timedelta
from urllib.parse import urlencode

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.interactions.models import InteractionAssignment, QualityEvaluation
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "s29-quality-review-secret-32b"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET, AUTH_TOKEN_SECRET=SECRET, AUTH_JWT_ALGORITHM="HS256"
)
BREAKDOWN = {
    "Accuracy": 14,
    "Empathy & tone": 12,
    "Greeting & ID&V": 8,
    "Policy compliance": 12,
    "Understanding need": 15,
}


async def _client(organisation, role, user=None):
    user = user or await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )

    return AuthenticatedTestAsyncClient(token=token), membership


async def _evaluation(organisation, interaction, **extra):
    return await QualityEvaluation.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        rubric_key="service-v1",
        total_score=61,
        score_breakdown=BREAKDOWN,
        status="final",
        evidence=[
            {
                "dimension": "Accuracy",
                "turn": 1,
                "start_ms": 6000,
                "end_ms": 21000,
                "note": "Quoted the right fee",
            }
        ],
        **extra,
    )


async def _handled_interaction(organisation, contact_centre, channel_connection, agent):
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
        ended_at=start + timedelta(minutes=3),
    )

    await InteractionAssignment.objects.acreate(
        interaction=interaction,
        agent=agent,
        queue=queue,
        status=InteractionAssignment.Status.ENDED,
        assigned_at=start,
    )

    return interaction


def _base(organisation):
    return f"/api/v1/{organisation.id}/interactions/quality"


@override_settings(**AUTH)
async def test_review_flow_notes_then_agent_acknowledges(
    db, organisation, contact_centre, channel_connection
):
    agent_client, agent_membership = await _client(organisation, "agent")
    agent = await factories.AgentProfileFactory.create(
        organisation=organisation, membership=agent_membership
    )
    mine = await _handled_interaction(
        organisation, contact_centre, channel_connection, agent
    )

    other = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
    )

    evaluation = await _evaluation(organisation, mine)
    hidden = await _evaluation(organisation, other)
    supervisor, _ = await _client(organisation, "supervisor")
    base = _base(organisation)

    listed = await supervisor.get(base)
    assert listed.status_code == 200, listed.content
    ids = {row["id"] for row in listed.json()["items"]}
    assert {str(evaluation.id), str(hidden.id)} <= ids
    row = next(r for r in listed.json()["items"] if r["id"] == str(evaluation.id))
    assert row["evidence"][0]["start_ms"] == 6000
    assert row["agent_ack"] == "none"
    assert row["can_acknowledge"] is False

    note = await supervisor.post(
        f"{base}/{evaluation.id}/notes", json={"body": "Verify ID before the fee."}
    )
    assert note.status_code == 200, note.content
    assert note.json()["reviewer_notes"][0]["body"] == "Verify ID before the fee."

    # The agent sees only conversations they handled.
    theirs = await agent_client.get(base)
    assert [r["id"] for r in theirs.json()["items"]] == [str(evaluation.id)]
    assert theirs.json()["items"][0]["can_acknowledge"] is True
    assert (await agent_client.get(f"{base}/{hidden.id}")).status_code == 404
    scoped = await supervisor.get(f"{base}?{urlencode({'interaction_id': mine.id})}")
    assert [r["id"] for r in scoped.json()["items"]] == [str(evaluation.id)]

    # Agents cannot write reviewer notes.
    denied = await agent_client.post(
        f"{base}/{evaluation.id}/notes", json={"body": "I did fine"}
    )
    assert denied.status_code == 403

    acked = await agent_client.post(
        f"{base}/{evaluation.id}/ack", json={"decision": "acknowledged"}
    )
    assert acked.status_code == 200, acked.content
    assert acked.json()["agent_ack"] == "acknowledged"
    assert acked.json()["can_acknowledge"] is False

    again = await agent_client.post(
        f"{base}/{evaluation.id}/ack", json={"decision": "disputed", "note": "x"}
    )
    assert again.status_code == 409


@override_settings(**AUTH)
async def test_dispute_needs_a_note_and_only_the_handling_agent_responds(
    db, organisation, contact_centre, channel_connection
):
    agent_client, membership = await _client(organisation, "agent")
    agent = await factories.AgentProfileFactory.create(
        organisation=organisation, membership=membership
    )
    interaction = await _handled_interaction(
        organisation, contact_centre, channel_connection, agent
    )
    evaluation = await _evaluation(organisation, interaction)
    supervisor, _ = await _client(organisation, "supervisor")
    base = _base(organisation)

    by_supervisor = await supervisor.post(
        f"{base}/{evaluation.id}/ack", json={"decision": "acknowledged"}
    )
    assert by_supervisor.status_code == 403

    empty = await agent_client.post(
        f"{base}/{evaluation.id}/ack", json={"decision": "disputed"}
    )
    assert empty.status_code == 422

    disputed = await agent_client.post(
        f"{base}/{evaluation.id}/ack",
        json={"decision": "disputed", "note": "The customer was verified at 0:12."},
    )
    assert disputed.status_code == 200, disputed.content
    body = disputed.json()
    assert body["agent_ack"] == "disputed"
    assert body["dispute_note"] == "The customer was verified at 0:12."


@override_settings(**AUTH)
async def test_failed_grade_has_no_score_and_can_be_retried(
    db, organisation, interaction, monkeypatch
):
    failed = await QualityEvaluation.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        rubric_key="service-v1",
        total_score=None,
        status="failed",
        failure_reason="invalid_json",
    )

    queued: list = []
    monkeypatch.setattr(
        "workers.ai_tasks.grade_interaction_quality.delay", queued.append
    )
    supervisor, _ = await _client(organisation, "supervisor")
    base = _base(organisation)

    listed = await supervisor.get(f"{base}?{urlencode({'status': 'failed'})}")
    (row,) = listed.json()["items"]
    assert row["total_score"] is None
    assert row["failure_reason"] == "invalid_json"
    assert row["score_breakdown"] == {}

    response = await supervisor.post(f"{base}/{failed.id}/retry")
    assert response.status_code == 202, response.content
    assert queued == [str(interaction.id)]

    await QualityEvaluation.objects.filter(pk=failed.pk).aupdate(
        status="final", total_score=70
    )
    assert (await supervisor.post(f"{base}/{failed.id}/retry")).status_code == 409


@override_settings(**AUTH)
async def test_other_workspace_cannot_see_or_ack(db, organisation, interaction):
    evaluation = await _evaluation(organisation, interaction)
    stranger_org = await factories.OrganisationFactory.create()
    stranger, _ = await _client(stranger_org, "owner")

    response = await stranger.get(f"{_base(stranger_org)}/{evaluation.id}")
    assert response.status_code == 404
