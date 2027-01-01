"""Retention, transcripts/recordings read and summary review."""

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.identity.models import OrganisationMembership
from apps.interactions.models import CallRecording, CallTranscript, InteractionSummary
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token
from workers.retention_tasks import enforce_recording_retention

pytestmark = pytest.mark.integration

SECRET = "recordings-test-secret"
AUTH_SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)


async def _client(*, user, organisation_id) -> AuthenticatedTestAsyncClient:
    token = await aissue_hs256_token(
        subject=str(user.pk),
        organisation_id=str(organisation_id),
        secret=SECRET,
    )
    return AuthenticatedTestAsyncClient(token=token)


async def _make_member(*, organisation, role) -> object:
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    return user


def _make_interaction(organisation, contact_centre, channel_connection):
    return factories.InteractionFactory(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
    )


async def _acreate_interaction(organisation, contact_centre, channel_connection):
    return await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
    )


def test_retention_purges_due_artifacts(
    db, organisation, contact_centre, channel_connection
):
    interaction = _make_interaction(organisation, contact_centre, channel_connection)
    due = CallRecording.objects.create(
        organisation=organisation,
        interaction=interaction,
        object_key="recordings/old.wav",
        status=CallRecording.Status.AVAILABLE,
        retention_due_at=timezone.now() - timezone.timedelta(days=1),
    )

    future = CallRecording.objects.create(
        organisation=organisation,
        interaction=interaction,
        object_key="recordings/new.wav",
        status=CallRecording.Status.AVAILABLE,
        retention_due_at=timezone.now() + timezone.timedelta(days=30),
    )

    transcript = CallTranscript.objects.create(
        organisation=organisation,
        interaction=interaction,
        format=CallTranscript.Format.JSON,
        storage_key="transcripts/old.json",
        status=CallTranscript.Status.AVAILABLE,
        retention_due_at=timezone.now() - timezone.timedelta(hours=2),
    )

    result = enforce_recording_retention(limit=500)

    assert result == {"recordings_purged": 1, "transcripts_purged": 1}
    due.refresh_from_db()
    transcript.refresh_from_db()
    assert due.status == CallRecording.Status.PURGED
    assert due.object_key == ""
    assert due.purged_at is not None
    assert transcript.status == CallTranscript.Status.PURGED

    future.refresh_from_db()
    assert future.status == CallRecording.Status.AVAILABLE


@override_settings(**AUTH_SETTINGS)
async def test_supervisor_can_read_artifacts_and_review_summary(
    db, organisation, contact_centre, channel_connection
):
    interaction = await _acreate_interaction(
        organisation, contact_centre, channel_connection
    )
    user = await _make_member(
        organisation=organisation, role=OrganisationMembership.Role.SUPERVISOR
    )

    recording = await CallRecording.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        object_key="recordings/one.wav",
        status=CallRecording.Status.AVAILABLE,
    )

    summary = await InteractionSummary.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        version=1,
        status=InteractionSummary.Status.COMPLETED,
        summary="It went fine.",
        model_name="none",
        prompt_version="v1",
    )

    client = await _client(user=user, organisation_id=organisation.id)
    recordings = await client.get(
        f"/api/v1/{organisation.id}/interactions/{interaction.id}/recordings"
    )
    assert recordings.status_code == 200
    assert [r["id"] for r in recordings.json()["items"]] == [str(recording.id)]

    review = await client.post(
        f"/api/v1/{organisation.id}/interactions/{interaction.id}/summaries/1/review",
        json={},
    )
    assert review.status_code == 200
    assert review.json()["status"] == InteractionSummary.Status.REVIEWED

    await summary.arefresh_from_db()
    assert summary.status == InteractionSummary.Status.REVIEWED
    assert summary.reviewed_by_id == user.pk


@override_settings(**AUTH_SETTINGS)
async def test_agent_cannot_review_summary(
    db, organisation, contact_centre, channel_connection
):
    interaction = await _acreate_interaction(
        organisation, contact_centre, channel_connection
    )
    user = await _make_member(
        organisation=organisation, role=OrganisationMembership.Role.AGENT
    )

    await InteractionSummary.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        version=1,
        status=InteractionSummary.Status.COMPLETED,
        summary="It went fine.",
        model_name="none",
        prompt_version="v1",
    )

    client = await _client(user=user, organisation_id=organisation.id)
    response = await client.post(
        f"/api/v1/{organisation.id}/interactions/{interaction.id}/summaries/1/review",
        json={},
    )
    assert response.status_code == 403


@override_settings(**AUTH_SETTINGS)
async def test_recordings_require_read_permission(
    db, organisation, contact_centre, channel_connection
):
    interaction = await _acreate_interaction(
        organisation, contact_centre, channel_connection
    )
    user = await _make_member(
        organisation=organisation, role=OrganisationMembership.Role.AGENT
    )
    client = await _client(user=user, organisation_id=organisation.id)
    response = await client.get(
        f"/api/v1/{organisation.id}/interactions/{interaction.id}/recordings"
    )
    assert response.status_code == 403


@override_settings(**AUTH_SETTINGS)
async def test_transcript_turns_count_from_the_recording_start(
    db, organisation, contact_centre, channel_connection
):
    from datetime import timedelta
    from unittest.mock import AsyncMock, patch

    interaction = await _acreate_interaction(
        organisation, contact_centre, channel_connection
    )
    user = await _make_member(
        organisation=organisation, role=OrganisationMembership.Role.SUPERVISOR
    )
    recording_start = timezone.now()
    interaction.started_at = recording_start - timedelta(seconds=5)
    await interaction.asave(update_fields=["started_at"])

    await CallRecording.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        object_key="recordings/one.ogg",
        status=CallRecording.Status.AVAILABLE,
        started_at=recording_start,
    )

    await CallTranscript.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        storage_key="transcripts/one.json",
        word_count=2,
    )

    spoken = recording_start.timestamp() + 7.25
    payload = {
        "history": [
            {
                "type": "message",
                "role": "user",
                "content": ["Hello there"],
                "metrics": {"started_speaking_at": spoken},
            }
        ]
    }

    client = await _client(user=user, organisation_id=organisation.id)

    with (
        patch(
            "apps.interactions.services.transcripts.artifacts.get_transcript_payload",
            AsyncMock(return_value=payload),
        ),
        patch(
            "apps.interactions.services.transcripts.artifacts.get_transcript_text",
            AsyncMock(return_value="user: Hello there"),
        ),
    ):
        response = await client.get(
            f"/api/v1/{organisation.id}/interactions/{interaction.id}/transcripts"
        )

    assert response.status_code == 200
    transcript = response.json()["items"][0]
    assert transcript["text"] == "user: Hello there"
    assert transcript["turns"] == [
        {"role": "user", "text": "Hello there", "at_seconds": 7.2, "interrupted": False}
    ]
